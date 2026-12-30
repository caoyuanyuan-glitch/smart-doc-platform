import os
import json
import re
import base64
import logging
import mimetypes
import threading
import httpx
import time
from concurrent.futures import ThreadPoolExecutor, wait
from openai import OpenAI
from app.utils.runtime_config import bootstrap_runtime_env, get_kimi_api_key, get_qwen_api_key

bootstrap_runtime_env()

# 完整审核规则（从review_rules模块导入）
from app.api.review_rules import (
    build_system_prompt,
    get_all_rules,
    ENGLISH_CORRECT_SPELLINGS,
    BRITISH_AMERICAN_SPELLINGS
)

logger = logging.getLogger(__name__)

# 分层提示词构建器
PROMPT_BUILDER_FALLBACK_ACTIVE = False
_prompt_builder_fallback_logged = False

# 审核 prompt 正文区的字符预算（不含 system prompt 与 checklist）。
# 历史实现使用硬编码 content[:6500]，导致超长 chunk 尾部被静默丢弃，
# 且 compute_chunk_coverage 只按 chunk range 统计，指标上恒为 100%。
# 这里改为环境变量可配 + 显式告警 + 句子边界回退。
_PROMPT_BODY_CHAR_LIMIT = 6500
_PROMPT_BODY_CHAR_LIMIT_ENV = "REVIEW_AI_PROMPT_BODY_CHAR_LIMIT"
_AUDIT_BASIS_CHAR_LIMIT = 3500
_AUDIT_BASIS_CHAR_LIMIT_ENV = "REVIEW_AI_AUDIT_BASIS_CHAR_LIMIT"
_prompt_truncation_warned = False


def clip_prompt_body(content: str, label: str = "audit.body") -> str:
    """按句子边界裁剪 prompt 正文，并记录被丢弃的字符数。

    裁剪发生在句子边界上，避免把半个词/半句话喂给模型——
    模型会把截断残片当成"原文就是这样"进而报出并不存在的拼写错误。
    超限时打印一次显式告警，使 prompt 层丢尾在日志里可观测。
    """
    global _prompt_truncation_warned
    text = str(content or "")
    limit = _env_int(_PROMPT_BODY_CHAR_LIMIT_ENV, _PROMPT_BODY_CHAR_LIMIT, minimum=1000)
    if len(text) <= limit:
        return text

    window = text[:limit]
    # 在窗口内回退到最近的句子/段落边界，避免截断在词中间。
    for sep in ("\n\n", "。", "！", "？", ". ", ".\n", "\n"):
        cut = window.rfind(sep)
        if cut > limit * 0.6:
            window = window[: cut + len(sep)]
            break
    dropped = len(text) - len(window)
    if not _prompt_truncation_warned:
        logger.warning(
            "[review.prompt] %s 超出 %s 字符预算，按句子边界裁剪，丢弃尾部 %s 字符（原 %s）。"
            "请调高分块上限或提高 %s，避免长文档尾部漏检。",
            label, limit, dropped, len(text), _PROMPT_BODY_CHAR_LIMIT_ENV,
        )
        _prompt_truncation_warned = True
    return window


def clip_audit_basis(audit_basis: str) -> str:
    """审核依据（checklist）同样可配上限，避免超长 checklist 挤占正文预算。"""
    text = str(audit_basis or "")
    limit = _env_int(_AUDIT_BASIS_CHAR_LIMIT_ENV, _AUDIT_BASIS_CHAR_LIMIT, minimum=500)
    return text[:limit]

class ReviewPromptBuilder:
    """审核提示词构建器（内置完整实现）。

    历史说明：仓库中从未存在 app.utils.prompt_builder 模块，仅 ai_client 残留 import
    引用，导致启动日志每次误报"模块加载失败，审查提示词构建功能降级"。此处直接内置
    章节感知 + 语言上下文的完整实现，接口（ReviewPromptBuilder / build_review_system_prompt）
    保持不变，消除误报且不降级任何能力。PROMPT_BUILDER_FALLBACK_ACTIVE 保留为 False
    供测试断言引用。
    """

    def __init__(self, *args, **kwargs):
        self.chapter_context = kwargs.get("chapter_context") or {}
        self.document_name = str(
            kwargs.get("document_name")
            or kwargs.get("filename")
            or self.chapter_context.get("document_name")
            or ""
        ).strip()
        self.language = str(kwargs.get("language") or "").strip()

    def build_audit_system_prompt(self):
        context_lines = []

        if self.document_name:
            context_lines.append(f"Document filename: {self.document_name}")

        chapter_title = str(self.chapter_context.get("title") or self.chapter_context.get("chapter") or "").strip()
        if chapter_title:
            context_lines.append(f"Chapter title: {chapter_title}")

        chapter_summary = str(self.chapter_context.get("summary") or self.chapter_context.get("context") or "").strip()
        if chapter_summary:
            context_lines.append(f"Chapter context: {chapter_summary[:500]}")

        if self.language:
            context_lines.append(f"Review language: {self.language}")

        if str(self.language or "").lower().startswith("en"):
            if not context_lines:
                return ""
            return "Additional review context:\n- " + "\n- ".join(context_lines)

        prompt = build_system_prompt()

        if not context_lines:
            return prompt

        return f"{prompt}\n\nAdditional review context:\n- " + "\n- ".join(context_lines)


def build_review_system_prompt(*args, **kwargs):
    return ReviewPromptBuilder(*args, **kwargs).build_audit_system_prompt()

ANTHROPIC_VERSION = "2023-06-01"
IMAGE_DRAFT_BATCH_SIZE = 2
IMAGE_DRAFT_MAX_WORKERS = 6
IMAGE_DRAFT_TOTAL_TIMEOUT = 95


def _is_valid_key(val):
    return bool(val) and val and "your-" not in val.lower()


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    """读取整数型环境变量；缺省、非法或低于下限时回退默认值。

    `minimum` 默认取 1（只挡非法负数）；prompt 字符预算这类配置
    在调用处显式传更大的下限（例如 500/1000），避免把预算配成
    一两个字符导致正文全丢。
    """
    try:
        value = int(str(os.environ.get(name, "") or "").strip())
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _provider_max_attempts():
    return max(1, _env_int("AI_PROVIDER_MAX_ATTEMPTS", 2))


def _audit_max_tokens(content_length: int = 0) -> int:
    """AI 审核输出 token 上限。

    按输入长度自适应：输入越长，允许的输出越大，避免大分块 JSON 被截断。
    仍受环境变量 AI_AUDIT_MAX_TOKENS 硬上限约束（默认 4096）。
    """
    base = max(1024, _env_int("AI_AUDIT_MAX_TOKENS", 4096))
    if content_length <= 0:
        return base
    # 输出预算 ≈ 输入字符数 / 3（英文）+ 固定余量，封顶 base 的 2 倍
    estimated = base + min(base, max(0, content_length // 3))
    return int(min(estimated, base * 2))


def _provider_http_timeout():
    connect_timeout = max(1.0, _env_float("AI_PROVIDER_CONNECT_TIMEOUT", "30"))
    read_timeout = max(5.0, _env_float("AI_PROVIDER_READ_TIMEOUT", "45"))
    return httpx.Timeout(connect_timeout, read=read_timeout)


def _strip_code_fence(text):
    if not text:
        return ""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    return text.strip()


def detect_source_lang(text: str = "", titles=None) -> str:
    for title in titles or []:
        t = title or ""
        if "_English_" in t or " User Manual" in t or t.endswith("_English") or "System Guide" in t:
            return "en"
        if "_中文_" in t or "中文" in t:
            return "zh"
    sample = text or ""
    cn = sum(1 for ch in sample if "\u4e00" <= ch <= "\u9fff")
    letters = sum(1 for ch in sample if ("A" <= ch <= "Z") or ("a" <= ch <= "z"))
    if letters >= 40 and letters >= cn * 3:
        return "en"
    return "zh"


def build_qa_answer_prompt(question: str, context: str, source_lang: str = "zh") -> str:
    excerpt = (context or "")[:12000]
    if source_lang == "en":
        return f"""Answer the question using ONLY the document excerpts below.

Document excerpts:
{excerpt}

Question: {question}

Rules:
1. Use the original English wording from the excerpts. Quote or closely follow the source sentences.
2. Keep product names, models, parameters, units, and terminology unchanged.
3. Do not paraphrase into simpler English when the source sentence already answers the question.
4. The source document is English: write the answer in English, matching the manual.
5. Inventing facts is forbidden. If the excerpts are unrelated, say the document does not contain this information.
6. Format the answer as Markdown lists, not a single paragraph:
   - A short heading line for each topic, for example `Thawing sequencing reagent cartridge 1:`
   - Numbered lists `1. 2. 3.` for operating steps
   - Unordered lists `- ` for table rows, models, times, and parameter variants
   - Blank line between sections
7. If the page has both "according to steps 1-6" and "the following procedure", put the former under a Tip heading and list only the numbered procedure that follows.
8. Keep original English wording inside each list item. Split source sentences into list items; do not glue steps or table rows into one block.
9. Do not list filenames or source paths in the answer.
10. Answer from this one manual only.

Output a JSON object with no markdown fence:
{{
  "answer": "user-facing answer in the source language",
  "source": "section, table, or paragraph"
}}
"""
    return f"""基于以下文档内容回答问题：

文档内容：
{excerpt}

问题：{question}

请按照以下要求回答：
1. 回答必须基于提供的文档内容，禁止编造信息
2. 只有在文档片段与问题完全无关时才说明"文档中未找到相关信息"；片段中已有操作步骤、注意事项或参数时必须作答
3. 引用来源写入 source 字段（章节名、表格行或段落位置）
4. 用说明书原文作答：优先摘录或紧贴原文句子，保留原文用词、句式和数字；不要意译成口语
5. 严格使用文档中的原始术语和专业词汇，不得自行改写成近义词
6. 保持文档中的产品名称、型号、参数、单位等专有信息完全不变
7. 说明书是中文时用中文原文作答；说明书是英文时用英文原文作答，不要把英文手册译成中文
8. answer 面向用户直接阅读：单条结论直接写；术语对照或表格有多条匹配时，用 Markdown 无序列表列出
9. 操作步骤、准备流程、开机/实验类问题必须按操作顺序用 Markdown 有序列表完整写出每一步；整理成列表时只改格式，不改原文语义
10. 当前页同时出现「根据步骤1-6 / 1-7」和「操作步骤如下」时：前者写入「提示」小节，只把「操作步骤如下」之后的编号作为有序列表
11. 只有「根据步骤1-6」而没有当前页操作步骤、且上下文有步骤1-6正文时，必须展开写入 answer
12. 不要在 answer 中列出文件名、文件路径或来源清单
13. 页面有插图、孔位图、试剂体积标注时，文字保留孔位和体积
14. 只根据当前提供的这一本说明书作答，不要把其他型号的内容混在一起

只输出 JSON 对象本身，不要使用 markdown 代码块包裹：
{{
  "answer": "给用户看的正文。操作步骤用有序列表，可含 Markdown，不含文件路径",
  "source": "引用来源"
}}
"""


class AIClient:
    def __init__(self):
        self.default_provider = os.getenv("DEFAULT_MODEL_PROVIDER", "qwen")
        self.qwen_api_key = get_qwen_api_key()
        self.qwen_base_url = os.getenv("QWEN_BASE_URL", os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
        self.qwen_model = os.getenv("QWEN_MODEL", os.getenv("DASHSCOPE_MODEL", "qwen-max"))
        self.qwen_enable_thinking = _env_bool("QWEN_ENABLE_THINKING", False)
        self.deepseek_api_key = os.getenv("DEEPSEEK_API_KEY")
        self.deepseek_model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

        self.arkclaw_api_key = os.getenv("ARKCLAW_API_KEY")
        self.arkclaw_base_url = os.getenv("ARKCLAW_BASE_URL", "https://api.arkclaw.com/v1")
        self.arkclaw_model = os.getenv("ARKCLAW_MODEL", "arkclaw-chat")

        # Kimi (Moonshot AI) 配置
        self.kimi_api_key = get_kimi_api_key()
        self.kimi_base_url = os.getenv("KIMI_BASE_URL", "https://api.moonshot.cn/v1")
        self.kimi_model = os.getenv("KIMI_MODEL", "moonshot-v1-8k")
        self.kimi_chat_timeout = _env_float("KIMI_CHAT_TIMEOUT", "20")
        self.provider_chat_timeout = _env_float("AI_PROVIDER_CHAT_TIMEOUT", "10")
        self.translation_timeout = _env_float("TRANSLATION_TIMEOUT", "60")

        self.proxy_api_key = os.getenv("OPENAI_API_KEY")
        self.proxy_base_url = os.getenv("OPENAI_BASE_URL")
        self.proxy_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.fallback_base_url = self.proxy_base_url or os.getenv("ANTHROPIC_BASE_URL")
        self.fallback_model = self.proxy_model or os.getenv("ANTHROPIC_MODEL", "claude-3-haiku-20240307")

        # 通用视觉插槽（visual）：任何 OpenAI 兼容的视觉模型端点均可接入。
        # 后续补充 key 时只需在 runtime.env 配置以下三个变量即可启用，无需改代码：
        #   VISUAL_API_KEY=<key>
        #   VISUAL_BASE_URL=https://<endpoint>/v1   （兼容 OpenAI 图片格式）
        #   VISUAL_MODEL=<model>                    （如 gpt-4o / doubao-vision / qwen-vl 等）
        # 并在 REVIEW_VISUAL_PROVIDERS 中加入 visual（如 REVIEW_VISUAL_PROVIDERS=visual）。
        # 不配置时该插槽自动不可用，不影响现有 qwen/kimi 视觉链。
        self.visual_api_key = os.getenv("VISUAL_API_KEY")
        # 未单独配置视觉端点时，回退到通用 OpenAI 兼容端点；key 仍要求独立配置，
        # 避免误用文本模型 key 打视觉请求。
        self.visual_base_url = os.getenv("VISUAL_BASE_URL") or os.getenv("OPENAI_BASE_URL")
        self.visual_model = os.getenv("VISUAL_MODEL", "gpt-4o")
        self.visual_timeout = _env_float("VISUAL_TIMEOUT", "45")

        timeout = _provider_http_timeout()

        self.qwen_client = OpenAI(
            api_key=self.qwen_api_key,
            base_url=self.qwen_base_url,
            timeout=timeout,
        ) if _is_valid_key(self.qwen_api_key) else None
        if self.qwen_client:
            print(f"[AI] Qwen 已连接, base_url={self.qwen_base_url}, model={self.qwen_model}")

        self.deepseek_client = OpenAI(
            api_key=self.deepseek_api_key,
            base_url="https://api.deepseek.com/v1",
            timeout=timeout,
        ) if _is_valid_key(self.deepseek_api_key) else None

        self.arkclaw_client = OpenAI(
            api_key=self.arkclaw_api_key,
            base_url=self.arkclaw_base_url,
            timeout=timeout,
        ) if _is_valid_key(self.arkclaw_api_key) else None

        # Kimi 客户端初始化
        self.kimi_client = OpenAI(
            api_key=self.kimi_api_key,
            base_url=self.kimi_base_url,
            timeout=timeout,
        ) if _is_valid_key(self.kimi_api_key) else None
        if self.kimi_client:
            print(f"[AI] Kimi (Moonshot) 已连接, base_url={self.kimi_base_url}, model={self.kimi_model}")

        # 通用视觉插槽客户端
        self.visual_client = None
        if _is_valid_key(self.visual_api_key) and self.visual_base_url:
            self.visual_client = OpenAI(
                api_key=self.visual_api_key,
                base_url=self.visual_base_url,
                timeout=timeout,
            )
            print(f"[AI] 通用视觉插槽已配置, base_url={self.visual_base_url}, model={self.visual_model}")

        # VL 视觉复核专用客户端：支持独立 base_url（代理/兼容端点场景）。
        # 仅当显式配置 QWEN_VL_BASE_URL / KIMI_VL_BASE_URL 时创建专用客户端，
        # 否则回退复用 qwen_client / kimi_client（跟随 QWEN_BASE_URL / KIMI_BASE_URL），
        # 默认行为保持不变。
        self.qwen_vl_base_url = os.getenv("QWEN_VL_BASE_URL") or self.qwen_base_url
        self.qwen_vl_client = None
        if _is_valid_key(self.qwen_api_key) and os.getenv("QWEN_VL_BASE_URL"):
            self.qwen_vl_client = OpenAI(
                api_key=self.qwen_api_key,
                base_url=self.qwen_vl_base_url,
                timeout=timeout,
            )
            print(f"[AI] Qwen VL 专用客户端已配置, base_url={self.qwen_vl_base_url}")

        self.kimi_vl_base_url = os.getenv("KIMI_VL_BASE_URL") or self.kimi_base_url
        self.kimi_vl_client = None
        if _is_valid_key(self.kimi_api_key) and os.getenv("KIMI_VL_BASE_URL"):
            self.kimi_vl_client = OpenAI(
                api_key=self.kimi_api_key,
                base_url=self.kimi_vl_base_url,
                timeout=timeout,
            )
            print(f"[AI] Kimi VL 专用客户端已配置, base_url={self.kimi_vl_base_url}")

        # MCAI Proxy 客户端（纯文本响应格式）
        mcai_base_url = os.getenv("MCAI_LLM_BASE_URL")
        mcai_api_key = os.getenv("MCAI_LLM_API_KEY")
        self.mcai_model = os.getenv("MCAI_LLM_MODEL", "monkeycode-pro/deepseek-v4-pro")
        self.mcai_base_url = (mcai_base_url or "").rstrip("/").replace("/v1", "").replace("/v2", "")
        self.mcai_api_key = mcai_api_key
        self.mcai_available = bool(self.mcai_base_url and _is_valid_key(mcai_api_key))
        self.last_chat_errors = []
        self.usage_events = []
        self.usage_lock = threading.Lock()
        self.disabled_providers = set()

        self.mcai_proxy_client = None
        if self.mcai_available:
            self.mcai_proxy_client = OpenAI(
                api_key=mcai_api_key,
                base_url=self.mcai_base_url,
                timeout=timeout,
            )
            print(f"[AI] MCAI Proxy 已连接, base_url={self.mcai_base_url}, model={self.mcai_model}")

        proxy_api_key = self.proxy_api_key
        proxy_base_url = self.fallback_base_url
        self.proxy_client = OpenAI(
            api_key=proxy_api_key,
            base_url=proxy_base_url,
            timeout=timeout,
        ) if _is_valid_key(proxy_api_key) and proxy_base_url else None
        if self.proxy_client:
            print(f"[AI] Proxy 回退已配置, base_url={proxy_base_url}, model={self.fallback_model}")

    @property
    def has_any_client(self):
        return self.qwen_client is not None or self.kimi_client is not None or self.arkclaw_client is not None or self.deepseek_client is not None or self.mcai_proxy_client is not None or self.proxy_client is not None

    def available_providers(self):
        providers = []
        if self.qwen_client and "qwen" not in self.disabled_providers:
            providers.append("qwen")
        if self.kimi_client and "kimi" not in self.disabled_providers:
            providers.append("kimi")
        if self.deepseek_client and "deepseek" not in self.disabled_providers:
            providers.append("deepseek")
        if self.arkclaw_client and "arkclaw" not in self.disabled_providers:
            providers.append("arkclaw")
        if self.mcai_proxy_client and "mcai" not in self.disabled_providers:
            providers.append("mcai")
        if self.proxy_client and "proxy" not in self.disabled_providers:
            providers.append("proxy")
        return providers

    def _provider_priority(self):
        ordered = ["qwen", "kimi", "deepseek", "arkclaw", "mcai", "proxy"]
        default_provider = (self.default_provider or "").strip().lower()
        if default_provider in ordered:
            ordered = [default_provider] + [name for name in ordered if name != default_provider]
        return ordered

    def _select_primary_provider(self, provider_results=None):
        priority = self._provider_priority()
        if provider_results:
            for name in priority:
                if (provider_results.get(name) or {}).get("status") == "ok":
                    return name
        for name in priority:
            if name in self.available_providers():
                return name
        return priority[0] if priority else "qwen"

    def provider_status(self, include_health=False):
        default_provider = (self.default_provider or "qwen").strip().lower() or "qwen"
        configured = {
            "qwen": self.qwen_client is not None,
            "kimi": self.kimi_client is not None,
            "deepseek": self.deepseek_client is not None,
            "arkclaw": self.arkclaw_client is not None,
            "mcai": self.mcai_proxy_client is not None,
            "proxy": self.proxy_client is not None,
        }
        enabled = {
            "qwen": configured["qwen"] and "qwen" not in self.disabled_providers,
            "kimi": configured["kimi"] and "kimi" not in self.disabled_providers,
            "deepseek": configured["deepseek"] and "deepseek" not in self.disabled_providers,
            "arkclaw": configured["arkclaw"] and "arkclaw" not in self.disabled_providers,
            "mcai": configured["mcai"] and "mcai" not in self.disabled_providers,
            "proxy": configured["proxy"] and "proxy" not in self.disabled_providers,
        }
        status = {
            "default_provider": default_provider,
            "priority": self._provider_priority(),
            "providers": enabled,
            "configured": configured,
            "available": [name for name, is_enabled in enabled.items() if is_enabled],
            "disabled": sorted(self.disabled_providers),
        }
        if not include_health:
            return status

        health = self.health_check()
        health_providers = health.get("providers", {})
        available = [name for name, item in health_providers.items() if item.get("status") == "ok"]
        status["available"] = available
        status["health"] = {
            "healthy": bool(health.get("healthy")),
            "ok_providers": int(health.get("ok_providers") or 0),
            "total_providers": int(health.get("total_providers") or 0),
            "primary": health.get("primary") or default_provider,
            "primary_status": health.get("primary_status") or "unknown",
            "providers": health_providers,
        }
        status["providers"] = {
            name: {
                "configured": configured.get(name, False),
                "enabled": enabled.get(name, False),
                "healthy": name in available,
                **(health_providers.get(name) or {}),
            }
            for name in status["priority"]
        }
        return status

    def _disable_provider(self, provider, reason=""):
        provider = str(provider or "").strip().lower()
        if not provider or provider in self.disabled_providers:
            return
        self.disabled_providers.add(provider)
        print(f"[AI] provider disabled: {provider} reason={reason[:120]}")

    def health_check(self):
        results = {}
        ping_msg = [{"role": "user", "content": "ping"}]

        providers = [
            ("qwen", self.qwen_client, self.qwen_model),
            ("kimi", self.kimi_client, self.kimi_model),
            ("deepseek", self.deepseek_client, self.deepseek_model),
            ("arkclaw", self.arkclaw_client, self.arkclaw_model),
            ("proxy", self.proxy_client, self.fallback_model),
        ]

        for name, client, model in providers:
            if not client:
                results[name] = {"status": "unavailable", "reason": "no_api_key"}
                continue
            try:
                start = time.time()
                response = client.chat.completions.create(
                    **self._build_kimi_request_kwargs(
                        model=model,
                        messages=ping_msg,
                        max_tokens=5,
                    ) if name == "kimi" else {
                        "model": model,
                        "messages": ping_msg,
                        "max_tokens": 5,
                        "temperature": 0,
                    }
                )
                elapsed = round((time.time() - start) * 1000)
                results[name] = {
                    "status": "ok",
                    "model": model,
                    "latency_ms": elapsed,
                }
            except Exception as e:
                results[name] = {
                    "status": "error",
                    "model": model,
                    "error": str(e)[:200],
                }

        if self.mcai_available:
            try:
                start = time.time()
                content = self._call_mcai_proxy(ping_msg, max_tokens=5, temperature=0)
                elapsed = round((time.time() - start) * 1000)
                results["mcai"] = {
                    "status": "ok" if content else "error",
                    "model": self.mcai_model,
                    "latency_ms": elapsed,
                }
            except Exception as e:
                results["mcai"] = {
                    "status": "error",
                    "model": self.mcai_model,
                    "error": str(e)[:200],
                }
        else:
            results["mcai"] = {"status": "unavailable", "reason": "no_api_key"}

        ok_count = sum(1 for r in results.values() if r.get("status") == "ok")
        primary = self._select_primary_provider(results)

        # 视觉链配置探测（不实际调用 API）：kimi/qwen/visual 是否可用作视觉复核
        visual_chain = []
        for name in str(os.getenv("REVIEW_VISUAL_PROVIDERS", "kimi,qwen,visual") or "").split(","):
            n = str(name or "").strip().lower()
            if n and n not in visual_chain:
                visual_chain.append(n)
        if not visual_chain:
            visual_chain = ["kimi"]
        # ai-status 必须展示复核实际使用的视觉模型，不能显示 chat 模型，
        # 否则会把 qwen-vl-plus 误读成 qwen-plus 而错判视觉链路失效。
        visual_models = {
            name: self._visual_model_for(name) for name in visual_chain
        }
        visual_providers = {}
        for name in visual_chain:
            if name == "kimi":
                available = bool(getattr(self, "kimi_vl_client", None) or getattr(self, "kimi_client", None))
            elif name == "qwen":
                available = bool(
                    getattr(self, "qwen_vl_client", None)
                    or getattr(self, "qwen_client", None)
                    or getattr(self, "dashscope_client", None)
                )
            elif name == "visual":
                available = bool(getattr(self, "visual_client", None))
            else:
                available = False
            visual_providers[name] = {
                "available": available,
                "model": visual_models.get(name, ""),
            }
        visual_any_available = any(p.get("available") for p in visual_providers.values())
        visual_verify_enabled = os.getenv("REVIEW_PDF_VISUAL_VERIFY", "true").strip().lower() not in {"0", "false", "no", "off"}
        try:
            visual_verify_limit = max(0, int(os.getenv("REVIEW_PDF_VISUAL_VERIFY_LIMIT", "24") or 0))
        except Exception:
            visual_verify_limit = 24

        return {
            "total_providers": len(results),
            "ok_providers": ok_count,
            "healthy": ok_count > 0,
            "preferred": (self.default_provider or "qwen").strip().lower() or "qwen",
            "primary": primary,
            "primary_status": results.get(primary, {}).get("status", "unknown"),
            "providers": results,
            "visual_chain": visual_chain,
            "visual_providers": visual_providers,
            "visual_any_available": visual_any_available,
            "visual_verify_enabled": visual_verify_enabled,
            "visual_verify_limit": visual_verify_limit,
        }

    def warmup(self):
        print("[AI] 启动预热：检测各 Provider 连通性...")
        status = self.health_check()
        for name, r in status.get("providers", {}).items():
            s = r.get("status", "?")
            if s == "ok":
                print(f"  [AI] {name} OK ({r.get('latency_ms', '?')}ms) model={r.get('model', '?')}")
            elif s == "error":
                print(f"  [AI] {name} ERROR: {r.get('error', '?')[:80]}")
            else:
                print(f"  [AI] {name} UNAVAILABLE: {r.get('reason', '?')}")
        print(f"[AI] 预热完成：{status['ok_providers']}/{status['total_providers']} 可用")
        return status

    def last_provider_errors(self):
        return list(self.last_chat_errors)

    @staticmethod
    def _extract_usage_value(usage, key):
        if usage is None:
            return None
        if isinstance(usage, dict):
            value = usage.get(key)
        else:
            value = getattr(usage, key, None)
        try:
            return int(value) if value is not None else None
        except Exception:
            return None

    def _record_usage_event(self, provider, model, usage, request_label="", review_id=None, elapsed_ms=None):
        prompt_tokens = self._extract_usage_value(usage, "prompt_tokens")
        completion_tokens = self._extract_usage_value(usage, "completion_tokens")
        total_tokens = self._extract_usage_value(usage, "total_tokens")
        if total_tokens is None and (prompt_tokens is not None or completion_tokens is not None):
            total_tokens = (prompt_tokens or 0) + (completion_tokens or 0)
        if prompt_tokens is None and completion_tokens is None and total_tokens is None:
            return

        event = {
            "timestamp": time.time(),
            "provider": str(provider or "").lower(),
            "model": str(model or ""),
            "request_label": str(request_label or "generic"),
            "review_id": review_id,
            "prompt_tokens": prompt_tokens or 0,
            "completion_tokens": completion_tokens or 0,
            "total_tokens": total_tokens or 0,
            "elapsed_ms": int(elapsed_ms) if elapsed_ms is not None else None,
        }
        with self.usage_lock:
            self.usage_events.append(event)
            if len(self.usage_events) > 200:
                self.usage_events = self.usage_events[-200:]

        print(
            f"[AI_USAGE] request={event['request_label']} review_id={review_id} "
            f"provider={event['provider']} model={event['model']} "
            f"prompt_tokens={event['prompt_tokens']} completion_tokens={event['completion_tokens']} "
            f"total_tokens={event['total_tokens']} elapsed_ms={event['elapsed_ms']}"
        )

    def get_usage_events(self, request_label=None, review_id=None, limit=50):
        with self.usage_lock:
            events = list(self.usage_events)
        if request_label:
            events = [event for event in events if event.get("request_label") == request_label]
        if review_id is not None:
            events = [event for event in events if event.get("review_id") == review_id]
        return events[-max(1, int(limit)):]

    def summarize_usage_events(self, request_label=None, review_id=None, limit=200):
        events = self.get_usage_events(request_label=request_label, review_id=review_id, limit=limit)
        summary = {
            "calls": len(events),
            "prompt_tokens": sum(event.get("prompt_tokens", 0) for event in events),
            "completion_tokens": sum(event.get("completion_tokens", 0) for event in events),
            "total_tokens": sum(event.get("total_tokens", 0) for event in events),
            "providers": {},
        }
        for event in events:
            provider = event.get("provider") or "unknown"
            summary["providers"][provider] = summary["providers"].get(provider, 0) + 1
        return summary

    def usage_dashboard(self, limit=50):
        events = self.get_usage_events(limit=limit)
        totals = {
            "calls": len(events),
            "prompt_tokens": sum(event.get("prompt_tokens", 0) for event in events),
            "completion_tokens": sum(event.get("completion_tokens", 0) for event in events),
            "total_tokens": sum(event.get("total_tokens", 0) for event in events),
        }

        by_request = {}
        by_provider = {}
        for event in events:
            request_label = str(event.get("request_label") or "generic")
            provider = str(event.get("provider") or "unknown")

            if request_label not in by_request:
                by_request[request_label] = {
                    "request_label": request_label,
                    "calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                }
            request_item = by_request[request_label]
            request_item["calls"] += 1
            request_item["prompt_tokens"] += int(event.get("prompt_tokens", 0) or 0)
            request_item["completion_tokens"] += int(event.get("completion_tokens", 0) or 0)
            request_item["total_tokens"] += int(event.get("total_tokens", 0) or 0)

            if provider not in by_provider:
                by_provider[provider] = {
                    "provider": provider,
                    "calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                }
            provider_item = by_provider[provider]
            provider_item["calls"] += 1
            provider_item["prompt_tokens"] += int(event.get("prompt_tokens", 0) or 0)
            provider_item["completion_tokens"] += int(event.get("completion_tokens", 0) or 0)
            provider_item["total_tokens"] += int(event.get("total_tokens", 0) or 0)

        recent_events = []
        for event in reversed(events):
            recent_events.append({
                "timestamp": event.get("timestamp"),
                "provider": event.get("provider") or "unknown",
                "model": event.get("model") or "",
                "request_label": event.get("request_label") or "generic",
                "review_id": event.get("review_id"),
                "prompt_tokens": int(event.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(event.get("completion_tokens", 0) or 0),
                "total_tokens": int(event.get("total_tokens", 0) or 0),
                "elapsed_ms": event.get("elapsed_ms"),
            })

        return {
            "limit": max(1, int(limit)),
            "totals": totals,
            "by_request": sorted(by_request.values(), key=lambda item: item["total_tokens"], reverse=True),
            "by_provider": sorted(by_provider.values(), key=lambda item: item["total_tokens"], reverse=True),
            "recent_events": recent_events,
        }

    def resolve_translation_model(self, requested_model=None):
        preferred = []
        requested = (requested_model or "").strip().lower()
        supported = ["qwen", "kimi", "deepseek", "arkclaw", "mcai", "proxy"]
        if requested in supported:
            preferred.append(requested)

        default_provider = (self.default_provider or "").strip().lower()
        if default_provider in supported and default_provider not in preferred:
            preferred.append(default_provider)

        for name in supported:
            if name not in preferred:
                preferred.append(name)

        availability = {
            "qwen": self.qwen_client is not None and "qwen" not in self.disabled_providers,
            "kimi": self.kimi_client is not None and "kimi" not in self.disabled_providers,
            "deepseek": self.deepseek_client is not None and "deepseek" not in self.disabled_providers,
            "arkclaw": self.arkclaw_client is not None and "arkclaw" not in self.disabled_providers,
            "mcai": self.mcai_proxy_client is not None and "mcai" not in self.disabled_providers,
            "proxy": self.proxy_client is not None and "proxy" not in self.disabled_providers,
        }
        for name in preferred:
            if availability.get(name):
                return name
        return None

    def _build_qwen_request_kwargs(self, **kwargs):
        model = str(kwargs.get("model") or self.qwen_model or "").strip().lower()
        if model.startswith("qwen3") or "QWEN_ENABLE_THINKING" in os.environ:
            kwargs.setdefault("extra_body", {})["enable_thinking"] = self.qwen_enable_thinking
        return kwargs

    # ------------------------------------------------------------------
    # 视觉链 provider 分派
    # ------------------------------------------------------------------
    def _visual_client_for(self, provider: str):
        """返回该 provider 的视觉调用客户端；不支持则返回 None。"""
        name = str(provider or "").strip().lower()
        if name == "kimi":
            return getattr(self, "kimi_vl_client", None) or getattr(self, "kimi_client", None)
        if name == "qwen":
            return (
                getattr(self, "qwen_vl_client", None)
                or getattr(self, "qwen_client", None)
                or getattr(self, "dashscope_client", None)
            )
        if name == "visual":
            # 通用 OpenAI 兼容视觉插槽：配置 VISUAL_API_KEY / VISUAL_BASE_URL /
            # VISUAL_MODEL 后即可启用，兼容 gpt-4o、doubao-vision 等任意视觉端点。
            return getattr(self, "visual_client", None)
        if name == "deepseek":
            # DeepSeek 仅有 deepseek-chat/reasoner 纯文本模型，不支持图像输入，
            # 让其返回 None 会让视觉复核链跳过 deepseek，避免每次白花 400。
            return None
        return None

    def _visual_model_for(self, provider: str) -> str:
        """视觉复核必须使用视觉模型，不能用文本模型传图。

        - kimi  → moonshot-v1-8k-vision-preview（Kimi Vision）
        - qwen  → qwen-vl-plus（DashScope 视觉模型，兼容 OpenAI 图片格式）
        - visual → VISUAL_MODEL（通用视觉插槽，默认 gpt-4o）
        - deepseek → 不支持视觉，返回空
        """
        name = str(provider or "").strip().lower()
        if name == "kimi":
            return os.getenv("KIMI_VL_MODEL", "moonshot-v1-8k-vision-preview")
        if name == "qwen":
            return os.getenv("QWEN_VL_MODEL", "qwen-vl-plus")
        if name == "visual":
            return os.getenv("VISUAL_MODEL", "gpt-4o")
        if name == "deepseek":
            return ""
        return ""

    # ------------------------------------------------------------------
    # 基础 chat 接口
    # ------------------------------------------------------------------
    def call_qwen(self, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        if not self.qwen_client:
            return None
        import time
        max_retries = _provider_max_attempts()
        retry_delay = 2
        for attempt in range(1, max_retries + 1):
            try:
                started_at = time.time()
                response = self.qwen_client.chat.completions.create(
                    **self._build_qwen_request_kwargs(
                        model=self.qwen_model,
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                )
                self._record_usage_event(
                    "qwen",
                    self.qwen_model,
                    getattr(response, "usage", None),
                    request_label=request_label,
                    review_id=review_id,
                    elapsed_ms=round((time.time() - started_at) * 1000),
                )
                return response.choices[0].message.content
            except Exception as e:
                error_str = str(e)
                if "429" in error_str and attempt < max_retries:
                    print(f"Qwen 引擎繁忙 (429), 等待 {retry_delay}s 后重试... (第 {attempt}/{max_retries} 次)")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                print(f"Qwen调用失败: {str(e)}")
                return None
        return None

    def call_deepseek(self, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        if not self.deepseek_client:
            return None
        import time
        # 评测可复现开关：设置 AI_TEMPERATURE_OVERRIDE=0 可固定输出，
        # 用于对比代码改动前后的准确率，避免模型随机性干扰归因。
        override = os.getenv("AI_TEMPERATURE_OVERRIDE", "").strip()
        if override:
            try:
                temperature = float(override)
            except ValueError:
                pass
        max_retries = _provider_max_attempts()
        retry_delay = 2
        for attempt in range(1, max_retries + 1):
            try:
                started_at = time.time()
                response = self.deepseek_client.chat.completions.create(
                    model=self.deepseek_model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature
                )
                self._record_usage_event(
                    "deepseek",
                    self.deepseek_model,
                    getattr(response, "usage", None),
                    request_label=request_label,
                    review_id=review_id,
                    elapsed_ms=round((time.time() - started_at) * 1000),
                )
                return response.choices[0].message.content
            except Exception as e:
                error_str = str(e)
                if "429" in error_str and attempt < max_retries:
                    print(f"DeepSeek 引擎繁忙 (429), 等待 {retry_delay}s 后重试... (第 {attempt}/{max_retries} 次)")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                print(f"DeepSeek调用失败: {str(e)}")
                return None
        return None

    def call_arkclaw(self, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        if not self.arkclaw_client:
            return None
        import time
        max_retries = _provider_max_attempts()
        retry_delay = 2
        for attempt in range(1, max_retries + 1):
            try:
                started_at = time.time()
                response = self.arkclaw_client.chat.completions.create(
                    model=self.arkclaw_model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature
                )
                self._record_usage_event(
                    "arkclaw",
                    self.arkclaw_model,
                    getattr(response, "usage", None),
                    request_label=request_label,
                    review_id=review_id,
                    elapsed_ms=round((time.time() - started_at) * 1000),
                )
                return response.choices[0].message.content
            except Exception as e:
                error_str = str(e)
                if "429" in error_str and attempt < max_retries:
                    print(f"ArkClaw 引擎繁忙 (429), 等待 {retry_delay}s 后重试... (第 {attempt}/{max_retries} 次)")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                print(f"ArkClaw调用失败: {str(e)}")
                return None
        return None

    def call_kimi(self, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        if not self.kimi_client:
            return None
        import time
        max_retries = _provider_max_attempts()
        retry_delay = 2
        for attempt in range(1, max_retries + 1):
            try:
                started_at = time.time()
                response = self.kimi_client.chat.completions.create(
                    **self._build_kimi_request_kwargs(
                        model=self.kimi_model,
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                )
                self._record_usage_event(
                    "kimi",
                    self.kimi_model,
                    getattr(response, "usage", None),
                    request_label=request_label,
                    review_id=review_id,
                    elapsed_ms=round((time.time() - started_at) * 1000),
                )
                return response.choices[0].message.content
            except Exception as e:
                error_str = str(e)
                if any(code in error_str for code in ("401", "incorrect_api_key", "invalid_api_key")):
                    self._disable_provider("kimi", error_str)
                if "429" in error_str and attempt < max_retries:
                    print(f"Kimi 引擎繁忙 (429), 等待 {retry_delay}s 后重试... (第 {attempt}/{max_retries} 次)")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                print(f"Kimi调用失败: {str(e)}")
                return None
        return None

    @staticmethod
    def _is_kimi_k2_family(model_name):
        normalized = str(model_name or "").strip().lower()
        return normalized.startswith("kimi-k2")

    def _build_kimi_request_kwargs(self, model, messages, max_tokens=2048, temperature=1.0, thinking=None, **extra):
        kwargs = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        kwargs.update(extra)
        if self._is_kimi_k2_family(model):
            thinking_type = thinking or "enabled"
            extra_body = dict(kwargs.get("extra_body") or {})
#             extra_body["thinking"] = {"type": thinking_type}
            kwargs["extra_body"] = extra_body
            kwargs["temperature"] = 0.6 if thinking_type == "disabled" else 1.0
        else:
            kwargs["temperature"] = temperature
        return kwargs

    def _call_mcai_proxy(self, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        if not self.mcai_available:
            return None
        import time as _time
        max_attempts = _provider_max_attempts()
        for attempt in range(1, max_attempts + 1):
            try:
                started_at = _time.time()
                headers = {
                    "Authorization": f"Bearer {self.mcai_api_key}",
                    "Content-Type": "application/json",
                }
                payload = {
                    "model": self.mcai_model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                }
                r = httpx.post(
                    f"{self.mcai_base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=max(5.0, _env_float("AI_PROVIDER_READ_TIMEOUT", "45")),
                )
                if r.status_code == 200:
                    content = r.text.strip()
                    try:
                        payload = r.json()
                    except Exception:
                        payload = None
                    if isinstance(payload, dict):
                        self._record_usage_event(
                            "mcai",
                            self.mcai_model,
                            payload.get("usage"),
                            request_label=request_label,
                            review_id=review_id,
                            elapsed_ms=round((_time.time() - started_at) * 1000),
                        )
                        choices = payload.get("choices") or []
                        if choices:
                            message = choices[0].get("message") or {}
                            parsed = (message.get("content") or "").strip()
                            if parsed:
                                return parsed
                        for key in ("content", "text", "result", "answer"):
                            parsed = str(payload.get(key) or "").strip()
                            if parsed:
                                return parsed
                    if content:
                        if content.startswith('"') and content.endswith('"'):
                            content = json.loads(content)
                        return content
                if r.status_code == 429 and attempt < max_attempts:
                    wait = 2 ** attempt
                    print(f"[AI] MCAI Proxy 429，等待{wait}s后重试 ({attempt}/{max_attempts})")
                    _time.sleep(wait)
                    continue
                print(f"[AI] MCAI Proxy 错误: HTTP {r.status_code} {r.text[:100]}")
                return None
            except Exception as e:
                if "429" in str(e) and attempt < max_attempts:
                    _time.sleep(2 ** attempt)
                    continue
                print(f"[AI] MCAI Proxy 调用失败: {str(e)[:100]}")
                return None
        return None

    def chat(self, messages, max_tokens=2048, fallback=True, temperature=0.3, kimi_thinking=None, skip_kimi=False, request_label=None, review_id=None, timeout=None, excluded_providers=None):
        # 优先级: DEFAULT_MODEL_PROVIDER 优先，其余按 Qwen > Kimi > DeepSeek > ArkClaw > Proxy
        self.last_chat_errors = []
        providers = []
        excluded = {str(item).strip().lower() for item in (excluded_providers or []) if str(item).strip()}
        ordered_specs = [
            ('qwen', 'Qwen', self.qwen_client, self.qwen_model),
            ('kimi', 'Kimi', self.kimi_client, self.kimi_model),
            ('deepseek', 'DeepSeek', self.deepseek_client, self.deepseek_model),
            ('arkclaw', 'ArkClaw', self.arkclaw_client, self.arkclaw_model),
            ('proxy', 'Proxy', self.proxy_client, self.fallback_model),
        ]
        default_provider = (self.default_provider or '').strip().lower()
        if default_provider:
            ordered_specs.sort(key=lambda item: 0 if item[0] == default_provider else 1)
        for provider_key, display_name, client, model in ordered_specs:
            if provider_key == 'kimi' and skip_kimi:
                continue
            if provider_key in excluded:
                continue
            if provider_key in self.disabled_providers:
                continue
            if client:
                providers.append((display_name, client, model))

        if providers:
            print(f"[AI] providers={', '.join(name for name, _, _ in providers)}")
            max_retries = _provider_max_attempts()
            retry_delay = 2
            is_translation_request = str(request_label or "").startswith("translation.")
            for name, client, model in providers:
                for attempt in range(1, max_retries + 1):
                    try:
                        started_at = time.time()
                        if name == 'Kimi':
                            request_kwargs = self._build_kimi_request_kwargs(
                                model=model,
                                messages=messages,
                                max_tokens=max_tokens,
                                temperature=temperature,
                                thinking=kimi_thinking,
                            )
                        elif name == 'Qwen':
                            request_kwargs = self._build_qwen_request_kwargs(
                                model=model,
                                messages=messages,
                                max_tokens=max_tokens,
                                temperature=temperature,
                            )
                        else:
                            request_kwargs = {
                                "model": model,
                                "messages": messages,
                                "max_tokens": max_tokens,
                                "temperature": temperature,
                            }
                        if timeout is not None:
                            effective_timeout = timeout
                        else:
                            timeout_value = self.kimi_chat_timeout if name == 'Kimi' else self.provider_chat_timeout
                            if is_translation_request:
                                timeout_value = max(timeout_value, self.translation_timeout)
                            effective_timeout = timeout_value
                        if isinstance(effective_timeout, (int, float)):
                            effective_timeout = httpx.Timeout(
                                connect=10.0,
                                read=float(effective_timeout),
                                write=30.0,
                                pool=10.0,
                            )
                        call_client = client.with_options(
                            timeout=effective_timeout,
                            max_retries=0,
                        )
                        response = call_client.chat.completions.create(**request_kwargs)
                        self._record_usage_event(
                            name,
                            model,
                            getattr(response, "usage", None),
                            request_label=request_label,
                            review_id=review_id,
                            elapsed_ms=round((time.time() - started_at) * 1000),
                        )
                        choice = response.choices[0]
                        content = choice.message.content or ""
                        if content.strip():
                            return content
                        self.last_chat_errors.append(f"{name}: 返回空内容")
                        print(f"[AI] {name} 返回空内容: finish_reason={getattr(choice, 'finish_reason', '')}")
                        break
                    except Exception as e:
                        error_str = str(e)
                        if name == 'Kimi' and any(code in error_str for code in ("401", "incorrect_api_key", "invalid_api_key")):
                            self._disable_provider("kimi", error_str)
                        if "429" in error_str and attempt < max_retries:
                            if is_translation_request:
                                print(f"[AI] {name} 引擎繁忙 (429)，翻译场景直接切换到下一个 Provider")
                                break
                            print(f"[AI] {name} 引擎繁忙 (429), 等待 {retry_delay}s 后重试... (第 {attempt}/{max_retries} 次)")
                            time.sleep(retry_delay)
                            retry_delay *= 2
                            continue
                        self.last_chat_errors.append(f"{name}: {error_str[:160]}")
                        print(f"[AI] {name} 调用失败: {error_str[:100]}")
                        break

                if not fallback:
                    return None

        if self.mcai_available:
            content = self._call_mcai_proxy(messages, max_tokens, temperature, request_label=request_label, review_id=review_id)
            if content and content.strip():
                return content

        return None

    def chat_with_provider(self, provider, messages, max_tokens=2048, temperature=0.3, request_label=None, review_id=None):
        """强制使用指定 provider 调用（不回退）。

        Args:
            provider: 'qwen' 或 'deepseek'
            messages: OpenAI 格式消息列表
            max_tokens, temperature: 模型参数
            request_label, review_id: 用量追踪

        Returns:
            str or None: 模型回复内容
        """
        provider = str(provider or "").strip().lower()

        provider_map = {
            "qwen": ("Qwen", self.qwen_client, self.qwen_model),
            "deepseek": ("DeepSeek", self.deepseek_client, self.deepseek_model),
            "kimi": ("Kimi", self.kimi_client, self.kimi_model),
            "arkclaw": ("ArkClaw", self.arkclaw_client, self.arkclaw_model),
            "proxy": ("Proxy", self.proxy_client, self.fallback_model),
        }

        if provider not in provider_map:
            print(f"[AI] chat_with_provider: unknown provider '{provider}', falling back to default chain")
            return self.chat(messages, max_tokens=max_tokens, temperature=temperature,
                           request_label=request_label, review_id=review_id)
        
        name, client, model = provider_map[provider]

        if not client:
            print(f"[AI] chat_with_provider: {name} not configured, falling back to default chain")
            return self.chat(messages, max_tokens=max_tokens, temperature=temperature,
                           request_label=request_label, review_id=review_id)

        print(f"[AI] chat_with_provider: using {name} ({model})")
        max_retries = _provider_max_attempts()
        retry_delay = 2
        is_translation_request = str(request_label or "").startswith("translation.")

        for attempt in range(1, max_retries + 1):
            try:
                started_at = time.time()
                if name == "Kimi":
                    request_kwargs = self._build_kimi_request_kwargs(
                        model=model, messages=messages,
                        max_tokens=max_tokens, temperature=temperature,
                    )
                elif name == "Qwen":
                    request_kwargs = self._build_qwen_request_kwargs(
                        model=model, messages=messages,
                        max_tokens=max_tokens, temperature=temperature,
                    )
                else:
                    request_kwargs = {
                        "model": model, "messages": messages,
                        "max_tokens": max_tokens, "temperature": temperature,
                    }
                timeout_value = self.kimi_chat_timeout if name == "Kimi" else self.provider_chat_timeout
                if is_translation_request:
                    timeout_value = max(timeout_value, self.translation_timeout)
                call_client = client.with_options(timeout=timeout_value, max_retries=0)
                response = call_client.chat.completions.create(**request_kwargs)
                self._record_usage_event(
                    name, model,
                    getattr(response, "usage", None),
                    request_label=request_label,
                    review_id=review_id,
                    elapsed_ms=round((time.time() - started_at) * 1000),
                )
                content = response.choices[0].message.content or ""
                if content.strip():
                    return content
                print(f"[AI] {name} 返回空内容")
                break
            except Exception as e:
                error_str = str(e)
                if "429" in error_str and attempt < max_retries:
                    if is_translation_request:
                        print(f"[AI] {name} 引擎繁忙 (429)，翻译场景停止重试")
                        break
                    print(f"[AI] {name} 引擎繁忙 (429), 等待 {retry_delay}s 重试 ({attempt}/{max_retries})")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                print(f"[AI] {name} 调用失败: {error_str[:100]}")
                break

        return None

    @staticmethod
    def _salvage_truncated_audit_json(text):
        stripped = _strip_code_fence(text) if text else ""
        match = re.search(r'"issues"\s*:\s*\[', stripped)
        if not match:
            return []
        cursor = match.end()
        length = len(stripped)
        issues = []
        while cursor < length:
            while cursor < length and stripped[cursor] in " \t\r\n,":
                cursor += 1
            if cursor >= length or stripped[cursor] in "]}":
                break
            if stripped[cursor] != "{":
                break
            depth = 0
            in_string = False
            escape = False
            end = cursor
            complete = False
            while end < length:
                char = stripped[end]
                if in_string:
                    if escape:
                        escape = False
                    elif char == "\\":
                        escape = True
                    elif char == '"':
                        in_string = False
                elif char == '"':
                    in_string = True
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            parsed = json.loads(stripped[cursor:end + 1])
                        except Exception:
                            parsed = None
                        if isinstance(parsed, dict):
                            issues.append(parsed)
                        cursor = end + 1
                        complete = True
                        break
                end += 1
            if not complete:
                break
        return issues

    @staticmethod
    def _extract_json(result, default):
        if not result:
            return default
        try:
            return json.loads(_strip_code_fence(result))
        except Exception:
            try:
                m = re.search(r"\{[\s\S]*\}", result)
                if m:
                    return json.loads(m.group(0))
            except Exception:
                pass
        stripped = _strip_code_fence(result) if result else ""
        truncated = bool(stripped) and stripped.count("{") > stripped.count("}")
        if truncated:
            salvaged = AIClient._salvage_truncated_audit_json(stripped)
            if salvaged:
                payload = dict(default) if isinstance(default, dict) else {"issues": []}
                payload["issues"] = salvaged
                payload["_degraded"] = True
                payload["_degraded_reason"] = "json_truncated_salvaged"
                return payload
            try:
                default["_degraded"] = True
                default["_degraded_reason"] = "json_truncated"
            except (TypeError, AttributeError):
                pass
        return default

    @staticmethod
    def _normalize_confidence(value, default=0):
        try:
            confidence = float(value)
            if confidence <= 1:
                confidence *= 100
            confidence = int(round(confidence))
        except Exception:
            confidence = default
        return max(0, min(100, confidence))

    @staticmethod
    def _normalize_severity(value, confidence=0):
        text = str(value or "").strip().lower()
        mapping = {
            "fatal": "fatal",
            "serious": "serious",
            "general": "general",
            "suggestion": "suggestion",
            "error": "serious",
            "warning": "general",
            "info": "suggestion",
        }
        severity = mapping.get(text, "general")
        if confidence < 70 and severity != "suggestion":
            return "suggestion"
        return severity

    @staticmethod
    def _clean_text(value, limit=500):
        text = str(value or "").strip()
        text = re.sub(r"\s+", " ", text)
        return text[:limit]

    @staticmethod
    def _format_image_step_text(value, limit=300):
        text = AIClient._clean_image_step_output(value)
        text = AIClient._clean_text(text, limit)
        if re.search(r"[A-Za-z]", text):
            text = re.sub(r'"([^"\n]{1,80})"', r'**\1**', text)
            text = re.sub(r'“([^”\n]{1,80})”', r'**\1**', text)
        return text

    @staticmethod
    def _extract_step_lines(text):
        lines = []
        in_steps = False
        for line in str(text or "").splitlines():
            raw = line.strip()
            if not raw or raw.startswith("```"):
                continue
            if re.match(r'^\*{0,2}"?(?:summary|relation_summary|used_style_guide_name)"?\*{0,2}\s*:', raw, re.I):
                continue
            if re.match(r'^\*{0,2}"?steps"?\*{0,2}\s*:', raw, re.I):
                in_steps = True
                continue
            if in_steps and raw in {"[", "]", "],", "}", "},"}:
                continue
            item = re.sub(r"^\s*(?:[-*•]|\d+[.)、]|步骤\s*\d+\s*[：:])\s*", "", raw).strip()
            item = item.strip('"\',，,')
            item = re.sub(r"\*\*([^*]+)\*\*", r"\1", item)
            if item and len(item) >= 6:
                lines.append(item)
        return lines

    @staticmethod
    def _coerce_image_steps(data, raw_text=""):
        candidates = []
        if isinstance(data, dict):
            for key in ("steps", "step", "operation_steps", "rewritten_steps", "instructions", "procedures", "操作步骤"):
                value = data.get(key)
                if value:
                    candidates.append(value)
            for key in ("content", "text", "result", "answer"):
                value = data.get(key)
                if isinstance(value, str):
                    candidates.extend(AIClient._extract_step_lines(value))
        elif isinstance(data, list):
            candidates.append(data)

        steps = []
        def add_step(value):
            text = str(value or "").strip()
            if not text:
                return
            if "\n" in text or re.search(r'^\s*```|(?:summary|relation_summary|used_style_guide_name|steps)', text, re.I):
                steps.extend(AIClient._extract_step_lines(text))
            else:
                steps.append(text)

        for item in candidates:
            if isinstance(item, list):
                for step in item:
                    add_step(step)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content") or item.get("step") or item.get("description")
                if text:
                    add_step(text)
            elif str(item).strip():
                add_step(item)

        if not steps and raw_text:
            raw_candidates = AIClient._extract_step_lines(raw_text)
            for item in raw_candidates:
                add_step(item)
        return steps

    @staticmethod
    def _clean_image_step_output(step):
        text = str(step or "").strip()
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"```$", "", text).strip()
        text = text.strip('"\',，,')
        if re.match(r'^\*{0,2}"?(?:summary|relation_summary|used_style_guide_name)"?\*{0,2}\s*:', text, re.I):
            return ""
        text = re.sub(r'^\*{0,2}"?steps"?\*{0,2}\s*:\s*\[?', "", text, flags=re.I).strip()
        text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
        return text.strip()

    def normalize_audit_issues(self, issues, content, source="ai", min_confidence=50):
        normalized = []
        if not isinstance(issues, list):
            return normalized

        # 去重：记录已报告的错误内容
        reported_errors = set()

        for item in issues:
            if not isinstance(item, dict):
                continue

            original_text = self._clean_text(item.get("original_text") or item.get("original"), 200)
            context = self._clean_text(item.get("context"), 500)
            suggestion = self._clean_text(item.get("suggestion") or item.get("expected"), 300)
            description = self._clean_text(item.get("description") or item.get("rule_description"), 300)
            chapter = self._clean_text(item.get("chapter") or item.get("section") or item.get("location"), 120)
            raw_category = self._clean_text(item.get("category"), 80)
            raw_type = self._clean_text(item.get("type"), 80)
            placeholder_categories = {"", "其他", "其它", "other"}
            if raw_category.lower() in placeholder_categories:
                category = raw_type or raw_category or "其他"
            else:
                category = raw_category
            rule = self._clean_text(item.get("rule") or item.get("rule_id"), 80) or ("AI" if source == "ai" else "")
            audit_basis = self._clean_text(item.get("audit_basis") or item.get("basis"), 200)
            issue_source = self._clean_text(item.get("source"), 40) or source
            status = self._clean_text(item.get("status"), 40) or "open"
            confidence = self._normalize_confidence(item.get("confidence"), 80 if source == "ai" else 0)
            severity = self._normalize_severity(item.get("severity"), confidence)

            if confidence < min_confidence:
                continue
            needs_human_review = bool(item.get("needs_human_review")) or (50 <= confidence < 75)
            if not description and not suggestion:
                continue
            if len(description) < 4 and len(suggestion) < 2:
                continue

            # 去重逻辑：同一错误内容 + 同一位置/章节才算重复，避免误杀不同页面的同类问题
            error_key = original_text.lower().strip()
            position_key = self._clean_text(item.get("position"), 80) or chapter
            dedupe_key = f"{error_key}|{position_key}"
            if dedupe_key in reported_errors:
                continue
            if dedupe_key:
                reported_errors.add(dedupe_key)

            if original_text:
                if len(original_text) == 1 and not re.search(r"[\u4e00-\u9fffA-Za-z]", original_text):
                    continue
                if content:
                    # PDF 提取文本与模型输出常有换行/空格差异，用空白归一化后再匹配
                    compact_original = re.sub(r"\s+", "", original_text)
                    compact_content = re.sub(r"\s+", "", content)
                    compact_context = re.sub(r"\s+", "", context or "")
                    if compact_original not in compact_content and (not context or compact_original not in compact_context):
                        continue
                    item["evidence_match_method"] = (
                        "exact" if original_text in content
                        else "normalized_whitespace"
                    )
                    item["raw_original_text"] = original_text
            elif source == "ai":
                continue

            if context and len(context) < len(original_text) and original_text:
                context = original_text

            normalized.append({
                "severity": severity,
                "category": category,
                "rule": rule,
                "chapter": chapter,
                "original_text": original_text,
                "context": context,
                "suggestion": suggestion,
                "description": description,
                "audit_basis": audit_basis,
                "confidence": confidence,
                "source": issue_source,
                "status": status,
                "position": self._clean_text(item.get("position"), 80),
                "source_models": list(item.get("source_models") or []),
                "consensus_score": max(0, min(100, int(item.get("consensus_score") or confidence))),
                "needs_human_review": needs_human_review,
                "evidence_match_method": item.get("evidence_match_method") or "",
                "raw_original_text": item.get("raw_original_text") or "",
            })

        return normalized

    def normalize_audit_observations(self, observations):
        normalized = []
        seen = {}
        if not isinstance(observations, list):
            return normalized
        for item in observations:
            if not isinstance(item, dict):
                continue
            title = self._clean_text(item.get("title"), 60)
            description = self._clean_text(item.get("description"), 300)
            if not title and not description:
                continue
            category = self._clean_text(item.get("category") or item.get("type"), 80) or "其他"
            severity = self._normalize_severity(item.get("severity"), self._normalize_confidence(item.get("confidence"), 70))
            confidence = self._normalize_confidence(item.get("confidence"), 70)
            key = (title or description[:80]).lower()
            payload = {
                "category": category,
                "severity": severity,
                "title": title or description[:60],
                "description": description or title,
                "confidence": confidence,
            }
            if key not in seen:
                seen[key] = payload
                normalized.append(payload)
                continue
            if confidence > int(seen[key].get("confidence") or 0):
                seen[key].update(payload)
        return normalized

    def _take_pending_observations(self):
        items = getattr(self, "_pending_audit_observations", None) or []
        self._pending_audit_observations = []
        return self.normalize_audit_observations(items)

    @staticmethod
    def _audit_issue_merge_key(issue):
        if not isinstance(issue, dict):
            return ""
        fields = [
            str(issue.get("rule") or "").strip().lower(),
            str(issue.get("category") or "").strip().lower(),
            str(issue.get("chapter") or "").strip().lower(),
            str(issue.get("original_text") or "").strip().lower(),
            str(issue.get("suggestion") or "").strip().lower(),
        ]
        return "||".join(fields)

    def _merge_audit_issue_sets(self, primary_issues, secondary_issues, primary_model, secondary_model):
        merged = []
        issue_map = {}

        def add_issue(issue, model_name, matched=False):
            item = dict(issue or {})
            key = self._audit_issue_merge_key(item)
            if not key:
                return
            existing = issue_map.get(key)
            if existing is None:
                item["source_models"] = [model_name] if model_name else []
                item["consensus_score"] = max(0, min(100, int(item.get("confidence") or 0)))
                issue_map[key] = item
                merged.append(item)
                return

            source_models = list(existing.get("source_models") or [])
            if model_name and model_name not in source_models:
                source_models.append(model_name)
            existing["source_models"] = source_models
            existing["confidence"] = max(int(existing.get("confidence") or 0), int(item.get("confidence") or 0))
            if matched:
                boosted = max(int(existing.get("confidence") or 0) + 8, int(item.get("confidence") or 0) + 8)
                existing["consensus_score"] = min(100, max(int(existing.get("consensus_score") or 0), boosted))
            else:
                existing["consensus_score"] = max(int(existing.get("consensus_score") or 0), int(item.get("confidence") or 0))

            if not existing.get("description") and item.get("description"):
                existing["description"] = item.get("description")
            if not existing.get("context") and item.get("context"):
                existing["context"] = item.get("context")
            if not existing.get("position") and item.get("position"):
                existing["position"] = item.get("position")

        for issue in primary_issues or []:
            add_issue(issue, primary_model)

        for issue in secondary_issues or []:
            add_issue(issue, secondary_model, matched=True)

        for issue in merged:
            source_models = list(issue.get("source_models") or [])
            issue["source_models"] = source_models
            if len(source_models) >= 2:
                if issue.get("severity") == "suggestion":
                    issue["severity"] = "general"
            elif int(issue.get("confidence") or 0) < 85 and issue.get("severity") == "serious":
                issue["severity"] = "general"
        return merged

    def _invoke_provider_audit(self, provider_key, messages, max_tokens, request_label=None, review_id=None):
        # 评测可复现开关：统一覆盖所有 provider 的审核 temperature。
        # 原先只在 call_deepseek 内部读取，切到 qwen/kimi/arkclaw/proxy 时
        # AI_TEMPERATURE_OVERRIDE 失效，评测输出不可复现。此处在分派层读取
        # 一次并显式下传，所有 provider 生效（deepseek 内部仍读一次，幂等）。
        _temperature = 0.2
        _override = os.getenv("AI_TEMPERATURE_OVERRIDE", "").strip()
        if _override:
            try:
                _temperature = float(_override)
            except ValueError:
                pass
        if provider_key == "qwen":
            return self.call_qwen(messages, max_tokens=max_tokens, temperature=_temperature, request_label=request_label, review_id=review_id)
        if provider_key == "kimi":
            return self.call_kimi(messages, max_tokens=max_tokens, temperature=_temperature, request_label=request_label, review_id=review_id)
        if provider_key == "deepseek":
            return self.call_deepseek(messages, max_tokens=max_tokens, temperature=_temperature, request_label=request_label, review_id=review_id)
        if provider_key == "arkclaw":
            return self.call_arkclaw(messages, max_tokens=max_tokens, temperature=_temperature, request_label=request_label, review_id=review_id)
        if provider_key == "proxy":
            return self.chat_with_provider(provider_key, messages, max_tokens=max_tokens, temperature=_temperature, request_label=request_label, review_id=review_id)
        return None

    def _run_provider_audit(self, provider_key, messages, content, request_label=None, review_id=None):
        provider_key = str(provider_key or "").strip().lower()
        max_tokens = _audit_max_tokens(len(str(content or "")))
        result = self._invoke_provider_audit(provider_key, messages, max_tokens, request_label=request_label, review_id=review_id)

        if not result:
            return []

        data = self._extract_json(result, {"issues": []})
        if data.get("_degraded"):
            salvaged_count = len(data.get("issues") or [])
            raw_len = len(str(result or ""))
            if salvaged_count:
                print(f"[AI] {provider_key} 审核响应 JSON 截断, 回收 {salvaged_count} 个已闭合问题 (len={raw_len})")
            else:
                print(f"[AI] {provider_key} 审核响应 JSON 截断解析失败, 该分块产出为空 (len={raw_len})")
                compact_tokens = min(1024, max_tokens)
                if compact_tokens:
                    compact_messages = list(messages) + [{
                        "role": "user",
                        "content": '只返回完整 JSON：{"issues":[...]}，最多 8 条最高优先级问题，issues 数组必须闭合。',
                    }]
                    retry_result = self._invoke_provider_audit(
                        provider_key,
                        compact_messages,
                        compact_tokens,
                        request_label=request_label,
                        review_id=review_id,
                    )
                    if retry_result:
                        retry_data = self._extract_json(retry_result, {"issues": []})
                        if retry_data.get("issues"):
                            data = retry_data
                            print(f"[AI] {provider_key} 截断后紧凑重试回收 {len(retry_data.get('issues') or [])} 个问题")
            data.pop("_degraded", None)
            data.pop("_degraded_reason", None)
        issues = self.normalize_audit_issues(data.get("issues", []), content, source="ai")
        observations = self.normalize_audit_observations(data.get("observations", []))
        pending = getattr(self, "_pending_audit_observations", None)
        if isinstance(pending, list):
            pending.extend(observations)
        for issue in issues:
            issue["source_models"] = [provider_key] if provider_key else []
            issue["consensus_score"] = int(issue.get("confidence") or 0)
        return issues

    # ------------------------------------------------------------------
    # 文档润色
    # ------------------------------------------------------------------
    @staticmethod
    def _strip_examples_from_guide(guide_text):
        """剔除句式清单表格中的"示例"列，仅保留"句式模板"列。"""
        lines = guide_text.split('\n')
        result = []
        for line in lines:
            s = line.strip()
            if s.startswith('|') and s.endswith('|'):
                parts = s.split('|')
                if len(parts) >= 4:
                    result.append('|' + parts[1] + '|' + parts[2] + '|')
                    continue
            result.append(line)
        return '\n'.join(result)

    @staticmethod
    def _is_invalid_polish_response(source_text, polished_text):
        candidate = str(polished_text or "").strip()
        if not candidate:
            return True

        normalized = re.sub(r"[\s\u3000\.,，。!！\?？:：;；\-—_()（）\[\]{}<>《》\"'`]+", "", candidate).lower()
        source_normalized = re.sub(r"[\s\u3000\.,，。!！\?？:：;；\-—_()（）\[\]{}<>《》\"'`]+", "", str(source_text or "")).lower()

        ack_like_responses = {
            "ok", "okay", "yes", "done", "received", "success",
            "好的", "收到", "明白", "完成", "已完成", "处理完成"
        }
        if normalized in ack_like_responses:
            return True

        if len(normalized) <= 4 and normalized and normalized not in source_normalized:
            return True

        return False

    def polish_text(self, text, style_guide=None, terminology=None, request_label="polish.text"):
        system = """你是一位严格的中文技术文档校对员。按以下优先级逐句处理待审核文本：

处理优先级（从高到低）：
1. 句式匹配：将每句与句式清单逐句比对并改写，优先匹配句式模板
2. 术语替换：将非标准术语替换为标准术语（术语库强制规则）
3. 风格规范：按写作风格指南中的禁用词、标点、格式规范修正
4. 其他规则：被动语态、双重否定、句子长度等微调

句式清单每行含三列：序号 | 句式模板 | 示例。
- 句式模板定义句式骨架（如"将...拨至【...】位置"）
- 示例展示该模板在真实文档中的用法，供你理解语境

句式匹配规则：
1. 对原句中每个"..."位置，确认原句自己提供了什么词，就用什么词
2. 对原句中模板外的部分（如操作对象、参数），完全保留原句自己的内容
3. 示例仅用于学习句式和动词选择，不得用于填充原句缺失的内容

强制规则：
- 原句写的是"开关"，输出必须是"开关"，不得改成示例里的"电源按钮"
- 原句写的是"开"，输出必须是"开"，不得改成示例里的"ON"
- 原句写的是"制备卡"，输出必须是"制备卡"，不得改成示例里的"样本制备卡"
- 原句没有提到的设备名、试剂名、步骤名，一律不得添加

输出：直接输出改写后的完整文本，无需解释。"""

        if terminology:
            term_lines = []
            for non_std, std in terminology.items():
                if non_std and std and non_std != std:
                    term_lines.append(f'  - "{non_std}" 必须替换为 "{std}"')
            if term_lines:
                term_section = "\n术语库强制替换规则（最高优先级）：\n" + "\n".join(term_lines) + "\n"
                system += term_section

        user_prompt = f"请润色以下文本：\n\n{text}"

        if style_guide:
            user_prompt = f"""句式清单如下。请严格逐句改写待审核文本。

关键：句式学模板，内容留原文。示例只能帮你理解模板怎么用，不能用来替换原文中的词。

===== 句式清单开始 =====
{style_guide}
===== 句式清单结束 =====

===== 待审核文本开始 =====
{text}
===== 待审核文本结束 =====

逐句改写，每句保留原文的具体名称和参数。"""

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt}
        ]
        result = self.chat(messages, max_tokens=4096, request_label=request_label)

        if not result:
            return {"original": text, "polished": text}

        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict) and "polished" in parsed:
                polished_value = parsed.get("polished")
                if self._is_invalid_polish_response(text, polished_value):
                    print(f"[AI] 润色结果无效，回退规则润色: {str(polished_value)[:80]}")
                    return {"original": text, "polished": text}
                return parsed
        except:
            pass

        if self._is_invalid_polish_response(text, result):
            print(f"[AI] 润色结果无效，回退规则润色: {result[:80]}")
            return {"original": text, "polished": text}

        return {"original": text, "polished": result.strip()}

    def qa_answer(self, question, context, request_label="qa.answer", source_lang=None, titles=None):
        lang = source_lang or detect_source_lang(context, titles)
        prompt = build_qa_answer_prompt(question, context, lang)
        messages = [{"role": "user", "content": prompt}]
        result = self.chat(messages, max_tokens=4096, request_label=request_label)

        parsed = self._extract_json(result, None)
        if isinstance(parsed, dict) and str(parsed.get("answer") or "").strip():
            return {
                "answer": str(parsed.get("answer") or "").strip(),
                "source": str(parsed.get("source") or "").strip(),
            }
        cleaned = _strip_code_fence(result or "")
        return {"answer": cleaned or "文档中未找到相关信息", "source": ""}

    def generate_document(self, topic, doc_type, template_text="", requirements=""):
        prompt = f"""
根据以下要求生成技术文档：

主题：{topic}
文档类型：{doc_type}

{"参考模板：" + template_text[:3000] if template_text else ""}

{"特殊要求：" + requirements if requirements else ""}

请生成一份专业的技术文档。对于中文技术文档，重点检查：
1. 术语解释 
2. 使用流程

输出格式：JSON
{{
  "title": "文档标题",
  "content": "文档内容（Markdown格式）",
  "sections": ["章节1", "章节2", ...],
  "word_count": 字数
}}
"""
        messages = [{"role": "user", "content": prompt}]
        result = self.chat(messages, max_tokens=4096)

        try:
            return json.loads(result)
        except:
            return {"title": topic, "content": result or "", "sections": [], "word_count": 0}

    @staticmethod
    def build_image_data_url(raw_bytes, file_name="", content_type=""):
        mime = content_type or mimetypes.guess_type(file_name or "")[0] or "image/png"
        return f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"

    def verify_review_issue_from_image(self, image_bytes, issue_payload, page_number=None, review_id=None, request_label="review.visual_verify", provider="kimi"):
        # provider 必须可切换：此前这里写死 kimi_client，导致 qwen 在回退链上
        # 永远拿不到接管机会（review.py 侧还会直接跳过非 kimi）。
        # 视觉链按 REVIEW_VISUAL_PROVIDERS 顺序尝试，任一 provider 故障即回退下一家。
        provider = str(provider or "kimi").strip().lower()
        client = self._visual_client_for(provider)
        if client is None:
            return {
                "decision": "error",
                "reason": f"{provider}_unavailable",
                "confidence": 0,
                "is_extraction_artifact": False,
            }
        if not image_bytes:
            return {"decision": "skipped", "reason": f"{provider}_unavailable", "confidence": 0}

        model = self._visual_model_for(provider)
        print(
            f"[视觉] 调用复核模型: provider={provider} model={model or '(未配置)'} "
            f"page={int(page_number or 0) or '?'} review_id={review_id} "
            f"label={request_label} 图片={len(image_bytes)}B",
            flush=True,
        )

        issue_payload = issue_payload or {}
        prompt = f"""
你是一名技术文档审核复核员，需要根据页面截图判断一个审核问题是否有图片证据支持。

页面信息：第 {int(page_number or 0) or '?'} 页
问题级别：{str(issue_payload.get('severity') or '')[:40]}
问题类别：{str(issue_payload.get('category') or '')[:80]}
原文片段：{self._clean_text(issue_payload.get('original_text'), 160)}
上下文：{self._clean_text(issue_payload.get('context'), 320)}
问题描述：{self._clean_text(issue_payload.get('description'), 220)}
修改建议：{self._clean_text(issue_payload.get('suggestion'), 220)}

请只根据图片可见证据判断：
1. `confirm`：页面中能直接看到该问题，或能看到足够强的支持证据。
2. `reject`：页面中看不到该问题，且更像 PDF 文本提取伪影、重复文本层、断行噪声、图标丢失或 OCR 误识别。
3. `uncertain`：图片证据不足，无法稳定确认。

版式问题只要截图里肉眼可见，必须 `confirm`，判定标准（满足任一即为问题）：
- 表格外框线/表头线明显比其他行线更粗（肉眼可见的粗细对比）；
- 单元格内容贴近单元格边界、行高明显小于内容所需、单元格文字互相挤压；
- 图片/图形明显偏离列中心或页面中心，且未与其他列对齐；
- 相邻单元格或相邻行的列宽/行高明显不一致；
- 同类元素（表头、图标、段落）样式不统一（粗细、字号、对齐不一致）；
- 段落/列表缩进明显不齐、字号或字重（加粗）与同级内容不一致、行距/段距明显异常；
- 文本层显示 ✖/× 等乘号或全角/半角括号形状与页面渲染不符（以页面实际显示为准）。
表格整体对齐整齐不能作为 reject 拥挤/粗线/未居中的理由；无法稳定判断时用 `uncertain`。
对「表格/版式」：截图中只要有表格或图，且看不到提取伪影，不要因为“排版整齐”而 `reject`；证据不够强时用 `uncertain`。
若该页除了上述主问题外，还肉眼可见其他独立的版式/图片问题（表格过挤、线条明显过粗、图片未居中、图片颜色异常、同类元素样式不统一、缩进/字号/加粗异常、文字说明与图标内容不符等），请逐一填入 `extra_issues`，每项给出该问题在页面上的位置与现象；没有则填空数组。`extra_issues` 只列与主问题相互独立的问题，不要重复主问题本身。

已知优先按伪影或可接受差异处理的场景：
- 双层文本层重复，例如同一句或同一短语重复叠加。
- 图标、按钮、软件控件在文本层缺失，但截图中界面显示正常。
- 弯引号和直引号混用、英文句号位于闭引号外。
- `following status`、`turn on it` 这类文本层可疑表达，但截图里语义正常或无法稳定读出。

输出严格 JSON：
{{
  "decision": "confirm|reject|uncertain",
  "reason": "一句话说明依据",
  "visible_text": "从图片中能读到的关键文字，读不到则留空",
  "confidence": 0,
  "is_extraction_artifact": false,
  "extra_issues": [
    {{
      "type": "crowded|thick_lines|image_off_center|color|style_mismatch|content_missing|indent|bold|symbol_shape",
      "reason": "一句话说明该问题在页面上的位置与现象",
      "confidence": 0
    }}
  ]
}}
""".strip()

        user_content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": self.build_image_data_url(image_bytes, file_name=f"review-page-{page_number or 0}.png")}
            },
        ]

        started_at = time.time()
        try:
            model = self._visual_model_for(provider)
            if provider == "kimi":
                response = client.with_options(timeout=self.visual_timeout, max_retries=0).chat.completions.create(
                    **self._build_kimi_request_kwargs(
                        model=model,
                        messages=[{"role": "user", "content": user_content}],
                        max_tokens=800,
                        thinking="disabled",
                    )
                )
            elif provider == "visual":
                # 通用 OpenAI 兼容视觉插槽（gpt-4o / doubao-vision / oneapi 等）：
                # 严禁套用 _build_qwen_request_kwargs 的 enable_thinking 等 qwen 专有
                # extra_body，否则非 qwen 端点会返回 400 参数错误。
                response = client.with_options(timeout=self.visual_timeout, max_retries=0).chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": user_content}],
                    max_tokens=800,
                    temperature=0.3,
                )
            else:
                response = client.with_options(timeout=self.visual_timeout, max_retries=0).chat.completions.create(
                    **self._build_qwen_request_kwargs(
                        model=model,
                        messages=[{"role": "user", "content": user_content}],
                        max_tokens=800,
                        temperature=0.3,
                    )
                )
            elapsed_ms = round((time.time() - started_at) * 1000)
            self._record_usage_event(
                provider,
                model,
                getattr(response, "usage", None),
                request_label=request_label,
                review_id=review_id,
                elapsed_ms=elapsed_ms,
            )
            result = response.choices[0].message.content or ""
            print(
                f"[视觉] 复核成功: provider={provider} model={model} page={int(page_number or 0) or '?'} "
                f"耗时={elapsed_ms}ms review_id={review_id}",
                flush=True,
            )
        except Exception as exc:
            print(
                f"[视觉] 复核失败: provider={provider} model={model or '(未配置)'} "
                f"page={int(page_number or 0) or '?'} review_id={review_id} 原因={self._clean_text(str(exc), 180)}",
                flush=True,
            )
            return {
                "decision": "error",
                "reason": self._clean_text(str(exc), 180),
                "confidence": 0,
                "is_extraction_artifact": False,
            }

        data = self._extract_json(result, {})
        decision = str(data.get("decision") or "").strip().lower()
        if decision not in {"confirm", "reject", "uncertain"}:
            decision = "uncertain"
        extra_issues = []
        raw_extra = data.get("extra_issues")
        if isinstance(raw_extra, list):
            known_types = {"crowded", "thick_lines", "image_off_center", "color", "style_mismatch", "content_missing", "indent", "bold", "symbol_shape"}
            for item in raw_extra[:6]:
                if not isinstance(item, dict):
                    continue
                issue_type = str(item.get("type") or "").strip().lower()
                if issue_type not in known_types:
                    continue
                extra_issues.append({
                    "type": issue_type,
                    "reason": self._clean_text(item.get("reason"), 160),
                    "confidence": self._normalize_confidence(item.get("confidence"), 0),
                })
        print(
            f"[视觉] 复核结论: provider={provider} decision={decision} "
            f"page={int(page_number or 0) or '?'} review_id={review_id} "
            f"extra_issues={len(extra_issues)} reason={self._clean_text(data.get('reason'), 120)}",
            flush=True,
        )
        return {
            "decision": decision,
            "reason": self._clean_text(data.get("reason"), 220),
            "visible_text": self._clean_text(data.get("visible_text"), 220),
            "confidence": self._normalize_confidence(data.get("confidence"), 0),
            "is_extraction_artifact": bool(data.get("is_extraction_artifact")),
            "extra_issues": extra_issues,
            "raw_text": self._clean_text(result, 500),
        }

    def _analyze_image_batch_to_draft(self, batch_images, batch_start, total_images, user_prompt=""):
        image_range = f"第 {batch_start + 1}-{batch_start + len(batch_images)} 张，共 {total_images} 张"
        draft_instruction = f"""
你是一名技术文档编写助手，需要基于这一组连续界面截图还原局部操作流程。

当前图片范围：{image_range}

你的任务：
1. 提取每张图片中的关键信息，只保留对操作理解有帮助的界面元素、按钮、输入框、提示文字和状态变化。
2. 分析这一组图片之间的局部顺序和依赖关系。
3. 输出局部操作步骤，步骤必须可执行、连贯、避免空泛描述。
4. 此阶段只做读图理解和初稿整理，暂时不套用模板或风格指南。

输出严格 JSON：
{{
  "summary": "这一组图片内容的总体说明",
  "relation_summary": "这一组图片之间的逻辑关系与排序依据",
  "steps": ["步骤1", "步骤2"]
}}

要求：
- 只输出 JSON。
- steps 必须体现清晰顺序。
- steps 必须直接描述用户动作，适合直接放进操作说明书。
- steps、summary、relation_summary 必须使用图片主要语言输出。中文图片输出中文，英文图片输出英文。
- 每个 step 尽量包含界面位置、操作对象、输入动作和结果页面。
- 如果图片表现的是登录、跳转、按钮点击、软键盘输入等界面流程，按真实操作顺序还原。
""".strip()

        if user_prompt:
            draft_instruction += f"\n\n用户补充要求：{user_prompt.strip()}"

        user_content = [{"type": "text", "text": draft_instruction}]
        for image in batch_images:
            user_content.append({
                "type": "image_url",
                "image_url": {"url": image.get("data_url")}
            })

        try:
            response = self.kimi_client.with_options(timeout=35, max_retries=0).chat.completions.create(
                **self._build_kimi_request_kwargs(
                    model=self.kimi_model,
                    messages=[{"role": "user", "content": user_content}],
                    max_tokens=1024,
                    thinking="disabled",
                )
            )
            result = response.choices[0].message.content
            finish_reason = response.choices[0].finish_reason
            if not result:
                print(f"[Kimi] image batch draft WARNING: {image_range}, empty content, finish_reason={finish_reason}, usage={response.usage}")
                return None
        except Exception as e:
            print(f"Kimi 局部图片初稿失败: {image_range}, {str(e)}")
            return None

        data = self._extract_json(result, {})
        if not isinstance(data, dict):
            print(f"[Kimi] image batch draft WARNING: {image_range}, invalid batch draft json")
            return None

        steps = data.get("steps") or []
        if not isinstance(steps, list):
            steps = [str(steps)] if steps else []
        steps = [step for step in steps if str(step).strip()]
        if not steps:
            print(f"[Kimi] image batch draft WARNING: {image_range}, empty batch draft steps")
            return None

        return {
            "summary": self._clean_text(data.get("summary"), 500),
            "relation_summary": self._clean_text(data.get("relation_summary"), 800),
            "steps": [self._format_image_step_text(step, 300) for step in steps],
            "image_range": image_range,
            "start": batch_start,
            "raw_text": str(result or ""),
        }

    def _analyze_small_image_set_to_draft(self, images, user_prompt=""):
        draft_instruction = f"""
你是一名技术文档编写助手，需要基于少量连续界面截图还原操作流程。

输出严格 JSON：
{{
  "summary": "总体说明，不超过 1 句",
  "relation_summary": "排序依据，不超过 1 句",
  "steps": ["步骤1", "步骤2"]
}}

要求：
- 只输出 JSON。
- 按图片顺序输出 steps，每张图片最多 2 个步骤。
- steps 必须描述用户动作和界面结果。
- steps、summary、relation_summary 必须使用图片主要语言输出。
- 英文步骤中的界面元素用 **粗体** 包裹。
""".strip()

        if user_prompt:
            draft_instruction += f"\n\n用户补充要求：{user_prompt.strip()}"

        user_content = [{"type": "text", "text": draft_instruction}]
        for image in images:
            user_content.append({
                "type": "image_url",
                "image_url": {"url": image.get("data_url")}
            })

        try:
            response = self.kimi_client.with_options(timeout=120, max_retries=0).chat.completions.create(
                **self._build_kimi_request_kwargs(
                    model=self.kimi_model,
                    messages=[{"role": "user", "content": user_content}],
                    max_tokens=4096,
                    thinking="disabled",
                )
            )
            result = response.choices[0].message.content
            finish_reason = response.choices[0].finish_reason
            if not result:
                print(f"[Kimi] small image draft WARNING: empty content, finish_reason={finish_reason}, usage={response.usage}")
                return None
        except Exception as e:
            print(f"Kimi 少量图片初稿失败: {str(e)}")
            return None

        data = self._extract_json(result, {})
        if not isinstance(data, dict):
            print("[Kimi] small image draft WARNING: invalid json")
            return None

        steps = data.get("steps") or []
        if not isinstance(steps, list):
            steps = [str(steps)] if steps else []
        steps = [step for step in steps if str(step).strip()]
        if not steps:
            print("[Kimi] small image draft WARNING: empty steps")
            return None

        return {
            "summary": self._clean_text(data.get("summary"), 500),
            "relation_summary": self._clean_text(data.get("relation_summary"), 800),
            "used_style_guide_name": "",
            "steps": [self._format_image_step_text(step, 300) for step in steps],
            "model": "kimi-draft",
            "raw_text": str(result or ""),
            "prompt_text": draft_instruction,
        }

    def _refine_image_steps_text(self, draft_data, style_guide_bundle=None, template_reference=None, user_prompt="", timeout=90):
        refine_instruction = f"""
你是一名技术文档编辑，需要基于图片分析初稿改写操作步骤。

图片分析初稿 JSON：
{json.dumps(draft_data, ensure_ascii=False)}

输出严格 JSON：
{{
  "summary": "改写后的总体说明",
  "relation_summary": "流程顺序依据",
  "used_style_guide_name": "实际使用的风格指南名称",
  "steps": ["步骤1", "步骤2"]
}}

要求：
- 只输出 JSON。
- 保留初稿中的真实界面对象、按钮、输入内容和流程顺序。
- steps 必须是非空数组，元素数量与初稿 steps 基本一致；如果无需改写，也要返回按模板/指南调整措辞后的原 steps。
- steps 必须使用初稿主要语言输出。英文步骤中的界面元素用 **粗体** 包裹，禁止使用引号。
- 不新增图片中没有出现的对象或动作。
""".strip()

        if style_guide_bundle and style_guide_bundle.get("guides"):
            guides = style_guide_bundle["guides"]
            if style_guide_bundle.get("mode") == "selected":
                guide = guides[0]
                refine_instruction += (
                    f"\n\n写作风格指南\n"
                    f"请严格遵循以下指南输出操作说明。\n"
                    f"文件名：{guide.get('name')}\n"
                    f"语言：{guide.get('language')}\n"
                    f"内容：\n{guide.get('content')}"
                )
            else:
                guide_blocks = []
                for guide in guides:
                    guide_blocks.append(
                        f"文件名：{guide.get('name')}\n"
                        f"语言：{guide.get('language')}\n"
                        f"内容：\n{guide.get('content')}"
                    )
                refine_instruction += (
                    "\n\n候选写作风格指南\n"
                    "请先判断初稿主要语言，再选择最匹配的一份风格指南执行。"
                    "中文优先使用中文指南，英文优先使用英文指南。"
                    "输出 JSON 时，used_style_guide_name 必须填写你实际采用的指南文件名。\n\n"
                    + "\n\n".join(guide_blocks)
                )

        if template_reference and template_reference.get("content"):
            refine_instruction += (
                f"\n\n模板参考文件\n"
                f"文件名：{template_reference.get('name')}\n"
                "当模板中存在与初稿匹配的内容（相同关键词、句式结构、动作描述等）时，必须优先采用模板中的写法、句式和动作描述。"
                "保留初稿里的真实对象、按钮文本、输入内容和页面名称，只替换句式表达。"
                "若初稿多处匹配模板不同段落，优先选择匹配度最高（关键词重叠最多、语义最接近）的表达；无法明确判定匹配度时，保留初稿原表达。\n"
                f"模板内容：\n{template_reference.get('content')}"
            )

        if user_prompt:
            refine_instruction += f"\n\n用户补充要求：{user_prompt.strip()}"

        refine_providers = []
        if self.kimi_client:
            refine_providers.append(("Kimi", self.kimi_client, self.kimi_model, "kimi"))
        if self.deepseek_client:
            refine_providers.append(("DeepSeek", self.deepseek_client, self.deepseek_model, "deepseek"))
        if self.arkclaw_client:
            refine_providers.append(("ArkClaw", self.arkclaw_client, self.arkclaw_model, "arkclaw"))



        for provider_name, client, model, model_key in refine_providers:
            try:
                request_kwargs = (
                    self._build_kimi_request_kwargs(
                        model=model,
                        messages=[{"role": "user", "content": refine_instruction}],
                        max_tokens=2048,
                        thinking="disabled",
                    )
                    if provider_name == "Kimi"
                    else {
                        "model": model,
                        "messages": [{"role": "user", "content": refine_instruction}],
                        "max_tokens": 2048,
                        "temperature": 1,
                    }
                )
                response = client.with_options(timeout=timeout, max_retries=0).chat.completions.create(**request_kwargs)
                result = response.choices[0].message.content
            except Exception as e:
                print(f"{provider_name} 初稿改写失败: {str(e)}")
                continue

            data = self._extract_json(result, {})
            if not isinstance(data, dict):
                print(f"[{provider_name}] refine WARNING: invalid json")
                continue
            steps = self._coerce_image_steps(data, result)
            if not steps:
                print(f"[{provider_name}] refine WARNING: empty steps, raw={self._clean_text(result, 300)}")
                continue
            return {
                "summary": self._clean_text(data.get("summary") or draft_data.get("summary"), 500),
                "relation_summary": self._clean_text(data.get("relation_summary") or draft_data.get("relation_summary"), 800),
                "used_style_guide_name": self._clean_text(data.get("used_style_guide_name"), 160),
                "steps": [self._format_image_step_text(step, 300) for step in steps],
                "model": f"kimi+{model_key}",
                "raw_text": str(result or ""),
                "prompt_text": refine_instruction,
            }

        return None

    def analyze_images_to_steps(self, images, user_prompt="", style_guide_bundle=None, template_reference=None):
        if not images:
            return None

        if not self.kimi_client:
            return None

        should_refine = bool(style_guide_bundle or template_reference or str(user_prompt or "").strip())

        if len(images) <= 4:
            small_draft = self._analyze_small_image_set_to_draft(images, user_prompt)
            if small_draft:
                draft_raw = small_draft.pop("raw_text", "")
                draft_prompt = small_draft.pop("prompt_text", "")
                if not should_refine:
                    small_draft["draft_raw"] = draft_raw
                    small_draft["draft_prompt"] = draft_prompt
                    return small_draft
                refined = self._refine_image_steps_text(
                    small_draft,
                    style_guide_bundle=style_guide_bundle,
                    template_reference=template_reference,
                    user_prompt=user_prompt,
                    timeout=90,
                )
                if refined:
                    refined["draft_raw"] = draft_raw
                    refined["draft_prompt"] = draft_prompt
                    refine_raw = refined.pop("raw_text", "")
                    refined["refined_raw"] = refine_raw
                    refined["refined_prompt"] = refined.pop("prompt_text", "")
                    return refined
                small_draft["draft_raw"] = draft_raw
                small_draft["draft_prompt"] = draft_prompt
                return small_draft
            print("[image-steps] small image draft failed, trying batch draft fallback")

        batches = [
            (start, images[start:start + IMAGE_DRAFT_BATCH_SIZE])
            for start in range(0, len(images), IMAGE_DRAFT_BATCH_SIZE)
        ]
        print(f"[image-steps] Kimi draft batches={len(batches)}, batch_size={IMAGE_DRAFT_BATCH_SIZE}")

        batch_drafts = []
        max_workers = min(IMAGE_DRAFT_MAX_WORKERS, len(batches))
        executor = ThreadPoolExecutor(max_workers=max_workers)
        future_map = {
            executor.submit(
                self._analyze_image_batch_to_draft,
                batch_images,
                start,
                len(images),
                user_prompt,
            ): start
            for start, batch_images in batches
        }
        done, pending = wait(future_map.keys(), timeout=IMAGE_DRAFT_TOTAL_TIMEOUT)
        for future in pending:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

        if pending:
            pending_starts = [future_map[future] + 1 for future in pending]
            print(f"[image-steps] batch drafts timed out, skipped_starts={pending_starts}")

        for future in done:
            start = future_map[future]
            try:
                draft = future.result()
            except Exception as e:
                print(f"[Kimi] image batch draft exception: start={start}, {str(e)}")
                draft = None
            if draft:
                batch_drafts.append(draft)

        if len(batch_drafts) != len(batches):
            print(f"[image-steps] batch drafts incomplete, expected={len(batches)}, got={len(batch_drafts)}")

        if not batch_drafts:
            print("[Kimi] image draft failed: no successful batch drafts")
            return None

        batch_drafts.sort(key=lambda item: item.get("start", 0))
        batch_raw_texts = [item.pop("raw_text", "") or "" for item in batch_drafts]
        draft_data = {
            "summary": "；".join([item.get("summary") or item.get("image_range") or "" for item in batch_drafts if item.get("summary") or item.get("image_range")]),
            "relation_summary": "；".join([item.get("relation_summary") or "" for item in batch_drafts if item.get("relation_summary")]),
            "steps": [step for item in batch_drafts for step in (item.get("steps") or [])],
            "batch_drafts": batch_drafts,
        }

        if len(batch_drafts) != len(batches):
            return {
                "summary": self._clean_text(draft_data.get("summary"), 500),
                "relation_summary": self._clean_text(draft_data.get("relation_summary"), 800),
                "used_style_guide_name": "",
                "steps": [self._format_image_step_text(step, 300) for step in draft_data.get("steps") or []],
                "model": "kimi-draft-partial",
                "draft_raw": " ||| ".join(batch_raw_texts),
            }

        if not should_refine:
            return {
                "summary": self._clean_text(draft_data.get("summary"), 500),
                "relation_summary": self._clean_text(draft_data.get("relation_summary"), 800),
                "used_style_guide_name": "",
                "steps": [self._format_image_step_text(step, 300) for step in draft_data.get("steps") or []],
                "model": "kimi-draft",
                "draft_raw": " ||| ".join(batch_raw_texts),
            }

        refine_instruction = f"""
你是一名技术文档编辑，需要基于图片分析初稿改写操作步骤。

图片分析初稿 JSON：
{json.dumps(draft_data, ensure_ascii=False)}

输出严格 JSON：
{{
  "summary": "改写后的总体说明",
  "relation_summary": "流程顺序依据",
  "used_style_guide_name": "实际使用的风格指南名称",
  "steps": ["步骤1", "步骤2"]
}}

要求：
- 只输出 JSON。
- 保留初稿中的真实界面对象、按钮、输入内容和流程顺序。
- steps 必须是非空数组，元素数量与初稿 steps 基本一致；如果无需改写，也要返回按模板/指南调整措辞后的原 steps。
- steps 必须使用初稿主要语言输出。英文步骤中的界面元素用 **粗体** 包裹，禁止使用引号。
- 不新增图片中没有出现的对象或动作。
""".strip()

        if style_guide_bundle and style_guide_bundle.get("guides"):
            guides = style_guide_bundle["guides"]
            if style_guide_bundle.get("mode") == "selected":
                guide = guides[0]
                refine_instruction += (
                    f"\n\n写作风格指南\n"
                    f"请严格遵循以下指南输出操作说明。\n"
                    f"文件名：{guide.get('name')}\n"
                    f"语言：{guide.get('language')}\n"
                    f"内容：\n{guide.get('content')}"
                )
            else:
                guide_blocks = []
                for guide in guides:
                    guide_blocks.append(
                        f"文件名：{guide.get('name')}\n"
                        f"语言：{guide.get('language')}\n"
                        f"内容：\n{guide.get('content')}"
                    )
                refine_instruction += (
                    "\n\n候选写作风格指南\n"
                    "请先判断初稿主要语言，再选择最匹配的一份风格指南执行。"
                    "中文优先使用中文指南，英文优先使用英文指南。"
                    "输出 JSON 时，used_style_guide_name 必须填写你实际采用的指南文件名。\n\n"
                    + "\n\n".join(guide_blocks)
                )

        if template_reference and template_reference.get("content"):
            refine_instruction += (
                f"\n\n模板参考文件\n"
                f"文件名：{template_reference.get('name')}\n"
                "当模板中存在与初稿匹配的内容（相同关键词、句式结构、动作描述等）时，必须优先采用模板中的写法、句式和动作描述。"
                "保留初稿里的真实对象、按钮文本、输入内容和页面名称，只替换句式表达。"
                "若初稿多处匹配模板不同段落，优先选择匹配度最高（关键词重叠最多、语义最接近）的表达；无法明确判定匹配度时，保留初稿原表达。\n"
                f"模板内容：\n{template_reference.get('content')}"
            )

        if user_prompt:
            refine_instruction += f"\n\n用户补充要求：{user_prompt.strip()}"

        refine_providers = []
        if self.kimi_client:
            refine_providers.append(("Kimi", self.kimi_client, self.kimi_model, "kimi"))
        if self.deepseek_client:
            refine_providers.append(("DeepSeek", self.deepseek_client, self.deepseek_model, "deepseek"))
        if self.arkclaw_client:
            refine_providers.append(("ArkClaw", self.arkclaw_client, self.arkclaw_model, "arkclaw"))


        print(f"[image-steps] refine providers={', '.join(name for name, _, _, _ in refine_providers)}")

        for provider_name, client, model, model_key in refine_providers:
            try:
                request_kwargs = (
                    self._build_kimi_request_kwargs(
                        model=model,
                        messages=[{"role": "user", "content": refine_instruction}],
                        max_tokens=2048,
                        thinking="disabled",
                    )
                    if provider_name == "Kimi"
                    else {
                        "model": model,
                        "messages": [{"role": "user", "content": refine_instruction}],
                        "max_tokens": 2048,
                        "temperature": 1,
                    }
                )
                response = client.with_options(timeout=90, max_retries=0).chat.completions.create(**request_kwargs)
                result = response.choices[0].message.content
            except Exception as e:
                print(f"{provider_name} 初稿改写失败: {str(e)}")
                continue

            data = self._extract_json(result, {})
            if not isinstance(data, dict):
                print(f"[{provider_name}] refine WARNING: invalid json")
                continue
            steps = self._coerce_image_steps(data, result)
            if not steps:
                print(f"[{provider_name}] refine WARNING: empty steps, raw={self._clean_text(result, 300)}")
                continue
            return {
                "summary": self._clean_text(data.get("summary") or draft_data.get("summary"), 500),
                "relation_summary": self._clean_text(data.get("relation_summary") or draft_data.get("relation_summary"), 800),
                "used_style_guide_name": self._clean_text(data.get("used_style_guide_name"), 160),
                "steps": [self._format_image_step_text(step, 300) for step in steps],
                "model": f"kimi+{model_key}",
                "draft_raw": " ||| ".join(batch_raw_texts),
                "refined_raw": str(result or ""),
            }

        print("[image-steps] refine failed, returning Kimi draft")
        return {
            "summary": self._clean_text(draft_data.get("summary"), 500),
            "relation_summary": self._clean_text(draft_data.get("relation_summary"), 800),
            "used_style_guide_name": "",
            "steps": [self._format_image_step_text(step, 300) for step in draft_data.get("steps") or []],
            "model": "kimi-draft",
            "draft_raw": " ||| ".join(batch_raw_texts),
        }

    def generate_qa_pairs(self, content, count=3):
        prompt = f"""
根据以下文档内容生成{count}个问答对：

文档内容：
{content[:6000]}

要求：
1. 问题应该涵盖文档中的不同方面（概念解释、关键参数、操作步骤等）
2. 答案应该准确、简洁，引用源文相关段落

请以JSON数组格式输出：
[
  {{"question": "问题1", "answer": "答案1", "category": "类别"}},
  {{"question": "问题2", "answer": "答案2", "category": "类别"}}
]
"""
        messages = [{"role": "user", "content": prompt}]
        result = self.chat(messages, max_tokens=2048)

        try:
            return json.loads(result)
        except:
            return []

    # ------------------------------------------------------------------
    # 文档审核 (AI 驱动的拼写/语法/风格检查)
    # ------------------------------------------------------------------
    def build_audit_prompt_payload(self, content, language=None, audit_basis="", chapter_context=None, document_name=None):
        global _prompt_builder_fallback_logged
        lang = language or "en"
        is_english = lang in ("en", "both")
        content = content or ""
        try:
            builder = ReviewPromptBuilder(
                document_type="technical_document",
                language=lang,
                document_name=document_name,
                chapter_context=chapter_context or {},
                load_from_db=True,
            )
            base_system_prompt = builder.build_audit_system_prompt()
        except Exception as e:
            print(f"[ai_client] 分层提示词构建失败，回退到静态规则: {e}")
            base_system_prompt = "" if is_english else build_system_prompt()

        if PROMPT_BUILDER_FALLBACK_ACTIVE and not _prompt_builder_fallback_logged:
            print("[ai_client] prompt_builder 模块缺失，当前使用保守降级提示词构建")
            _prompt_builder_fallback_logged = True

        if is_english:
            context_block = f"\n\n{base_system_prompt}" if base_system_prompt.strip() else ""
            system_prompt = f"""You are a senior reviewer for regulated English technical documents in medical devices, IVD, and research instruments.
{context_block}
REVIEW GOAL:
- Behave like a human release reviewer, not a grammar checker.
- Prioritize content issues that affect release approval, compliance, user operation, safety, information completeness, terminology consistency, table content integrity, figure references, revision history, default credentials, IP/URL exposure, and legally sensitive statements.
- Style, readability, redundancy, punctuation habits, spacing, and similar quality issues SHOULD be reported only when they affect release approval, compliance, or user operation, and as severity=suggestion. Keep fatal/serious/general for safety, compliance, operability, completeness, and consistency problems. Do not pad the report with acceptable style variations.

ADDITIONAL MANUAL REVIEW CHECKS:
- Cross-reference semantics: report when a reference such as Section X.X, Figure X, or Table X points to missing content or clearly mismatched topic content. Use category "编号引用".
- Readability: report sentences longer than 80 characters without proper punctuation breaks, or word order that makes the sentence hard to understand. Use category "可读性".
- Mutually exclusive step order: report when the described order is logically inconsistent, such as performing a dependent operation after power-off.
- Step merge suggestion: suggest merging adjacent steps only when the action is identical and the wording overlap is above 90 percent, with only parameter differences.
- Index page accuracy: report when a table of contents or index page number does not match the actual chapter page. Use category "编号引用".
- Trademark and proper-name casing: report when brand names such as macOS, DNBSEQ, or GenSeq use inconsistent official casing within the same document. Use category "术语一致性".
- Step reference logic: when the text references "see Step N", "as shown in step N", or "after completing step N", verify not only existence and numbering continuity but also whether the referenced step's actual content logically matches the citing context. Report as `suggestion` severity if mismatched, citing the referenced step's actual content and the expected content at the citing location. Do not report if the referenced step's content cannot be confirmed (confidence must be >= 70).
- Subject-verb agreement and singular/plural form: report ONLY clear third-person singular mismatches within a complete sentence that break comprehension, such as "the system apply" -> "the system applies", "the kit run" -> "the kit runs". Do NOT report isolated word-level grammar preferences, acceptable technical-writing variants (e.g. "data is" vs "data are", "the" vs "a" article choices), or singular/plural variants where both forms are used for the same field (e.g. one place says "reagent" and another "reagents") unless the inconsistency confuses the meaning. Use category "语法与表达" with severity serious for the verb mismatch, and category "术语一致性" for noun number inconsistency.
- Step applicability: report when a step is only valid for a subset of the software/platforms/flow-cell types mentioned in the document (e.g. the sub-paths or file names differ across bioinformatics software) and should be removed, merged, or explicitly marked as conditional. Use category "信息不完整" or "冗余", severity suggestion.
- Abbreviation casing consistency: report when the same abbreviation is written with inconsistent capitalization within the same context (e.g. lowercase "p" vs "P", "s" vs "S", "dna" vs "DNA"). Use category "术语一致性", severity suggestion. Do not report single-letter tokens in isolation unless the casing conflict is visible in the same excerpt.

SEMANTIC QUALITY CHECKS (apply sentence by sentence, not only word by word):
- Redundancy: report filler lead-ins with no information value (such as "About this guide" or "The following section will introduce"), redundant auxiliaries ("please click" -> "click"), and the same fact restated in a later section. Use category "冗余".
- Accuracy: report wording that does not match the actual interface or behavior, and descriptions that resemble but do not name the real object. Use category "表述不准确".
- Completeness: report operation steps missing a required follow-up action, and step results without a closing action. Use category "信息不完整".
- Consistency: report the same object, action, term, or abbreviation described inconsistently across sections, including case inconsistency and inconsistent punctuation in parallel list items; cite both occurrences and give the unified form. Use category "一致性".
- Tone and direction: report honorifics such as "please" added to operation steps, except text shown in the UI itself. Only suggest deleting or correcting text that exists; never suggest adding words the excerpt does not contain. Use category "语气".
- Figure/table continuity: report a missing sentence-ending mark where a table or figure caption runs straight into the following body text. Use category "图表衔接".
- Sentence constituents: report missing or extra characters that break the sentence, and name the affected constituent. Use category "句子成分".
Each semantic issue must quote the complete sentence from the excerpt as evidence, and the same defect must not be reported twice.

GENERALIZATION (generalize detection, not severity):
- After confirming one concrete issue with textual evidence in the excerpt, actively scan the same excerpt and the wider document for analogous cases: other rows of the same table, other parameters/steps in the same section, and other occurrences of the same wording or term. Report all of them instead of only the first.
- Generalize only within the same object class: differences across different standard families, models, or configuration items are NOT issues. Each generalized hit still needs its own evidence from the current text and must pass the adjudication protocol; when evidence is insufficient, set needs_human_review=true and never invent from historical examples or assumptions.

MANDATORY CONTENT CHECKS (report as serious/fatal when violated, with evidence):
- Safety/grounding statements: report when a safety warning, protective-grounding instruction, or electrical-safety statement is truncated, contradicts another statement in the same excerpt, or misses a required protective-action clause (e.g. grounding requirements without wiring instructions). Category "安全合规".
- Permission/access statements: report when a function is stated as restricted (e.g. "admin only", "available to administrator") but the excerpt provides no administrator configuration path, or the permission wording is ambiguous about who can perform the action. Category "法规合规" or "信息不完整".
- UI status/transition descriptions: report when a UI state transition (pause/resume, start/stop, selection) omits the trigger action or the resulting state is unclear from the text alone. Category "操作步骤" or "信息不完整".
- Troubleshooting/fault content: report when a fault-troubleshooting step ends without a resolution or references a missing table/figure/step that is required for the user to continue. Category "信息不完整" or "编号引用".

🚫 FORBIDDEN issue types (reporting any of these is an error):
- ❌ Unicode-equivalent character differences (e.g. µ U+00B5 vs μ U+03BC, full-width vs half-width digits, minus sign U+2212 vs hyphen U+002D) where both render identically
- ❌ Issues where the original field is shorter than 2 meaningful characters
- ❌ Pure formatting differences that are visually identical
- ❌ Excerpt-boundary artifacts reported as completeness defects: missing sections, headings without body text, truncated sentences, table header cells whose rows fall outside the excerpt, table-of-contents lines, or "the document/excerpt is incomplete"
- ❌ Low-value English rewrite issues that do not affect meaning, compliance, or user operation: article choices (a/the), gerund vs infinitive style, singular/plural variants, word-order or phrasing preferences, British/American spelling variants where both forms are standard, and subject-verb agreement variations where the sentence remains clearly understandable. Report these only when the variation changes the meaning, breaks a complete sentence, or affects release/compliance.

Quality issues such as abbreviation expansion, gerund vs noun, and style preferences SHOULD be reported ONLY when they affect formatting compliance or operability, and as severity=suggestion. Do not report acceptable, unambiguous variants for padding.

SPACING / REPETITION / CASING THREE-WAY CLASSIFICATION (dify v5 精修，按形态判，不按"有没有空格"一刀切):
- Spacing — REPORT as severity=general (typographic error, NOT a style preference):
  (A) space BEFORE punctuation: `Shut down , and`, `Maintenance .`, `No .`, `Read standards ,`, `Sample Amount ;` — comma/period/semicolon/colon/closing-paren preceded by a space;
  (B) glued words missing a space: `reagentsand`, `supplyor`, `Carriermodule`, `communicationport`, `Tubebarcode`, `thetechnical`;
  (C) missing space between a number and a unit (e.g. `5mL`, `40℃` where a space is required by the house style).
- Spacing — DO NOT report (PDF extraction artifacts):
  (C) letter-by-letter spaced text `E n s u re  t h a t` (font/ToUnicode mapping artifact);
  (D) space after a bullet symbol or between a button name and its description (` 18 Megohms`, `Green: the device is running`) — the bullet/icon itself is missing from the text layer.
- Repetition — REPORT as severity=general: (A) adjacent word/short-phrase duplication `mains supply supply`, `For For Research Use Only`, `the the device` — a real error even in a repeated footer block; report it ONCE per document.
- Repetition — DO NOT report: (B) a heading or whole sentence appearing twice in one excerpt (`FCC statement` / `FCC statement User Manual 4`) — header+body concatenation artifact.
- Casing — REPORT only normative references (`part 15`→`Part 15`, `section 5`→`Section 5`, `table 3`→`Table 3`, `figure 2`→`Figure 2`, `chapter 4`→`Chapter 4`) and the same proper noun written two ways on ONE page where a majority form exists. DO NOT report title-case vs body-case of ordinary nouns, index/TOC entry casing (follow actual body usage), or sentence-initial capitalization.

BASELINE & EVIDENCE HARD CONSTRAINTS (violation invalidates the issue):
1. The excerpt text is the ONLY source of truth. Numbers, specs, addresses, and term spellings not present in the excerpt are NOT comparison baselines. The sole exception: within-excerpt consistency of multiple writings of the same term — count majority vs minority inside the excerpt and report ONLY the minority form.
2. NEVER compare against: Chinese/other-language volume, other models, other market versions, knowledge base, historical annotations, historical reports, or other part numbers. An issue mentioning "Chinese version…" / "knowledge base shows…" / "annotation mentions…" is invalid.
3. Every quote must be a verbatim contiguous substring of the excerpt, with 3–6 words of context on both sides; never an isolated word or a stitched `...` fragment. Location must be the real section heading (chapter>section>subsection), never a PDF/page/line number.
4. Do not use a diagnosis signal (poor/OCR page, garble ratio, image ratio) to assert "missing section/parameter" or assign high confidence — only to sort or flag for human review.

PRE-OUTPUT SELF-CHECK (delete the line if ANY hits; never keep "for reference only"):
⑨ The problem text says "do not report / not an issue / normal / no change needed / keep as is" → self-denial, DELETE the whole line.
⑩ The problem is an empty phrase ("formatting", "same as above", "spelling error") or has no concrete fix → COMPLETE or DELETE.
⑪ Same defect type repeated at multiple spots in one excerpt → MERGE into one line, list locations separated by `<br>`.
⑫ The quote is a document-wide footer declaration (`For For Research Use Only`) → report ONCE, never repeat within the same excerpt.

ADJUDICATION PROTOCOL (run before finalizing the severity of ANY issue):
1. Four checks: (a) consistency claims must compare the SAME object — differences across different standard systems, different models, or different configuration items are NOT inconsistency; (b) search for fallback declarations such as "subject to the actual purchased instrument" or "the following shows the most complete configuration" — such statements greatly weaken any "misleading content" claim; (c) for suspected numeric conflicts, verify arithmetic self-consistency first — when the sum of module-level values (per-module power/dimensions) equals the system-level value, do NOT report a conflict, at most report missing standard/optional labels as severity=suggestion; (d) would the user actually fail to complete the task? If not, downgrade or drop.
2. Accuracy of standard names, regulatory terms, and product model numbers must NEVER be judged from memory: assign a severity only when the authoritative text is verifiable; otherwise report the doubt with needs_human_review=true and never as a spelling/expression error. Example: GB/T 18268 is officially titled "电设备" while GB/T 42125 uses "电气设备" — different standard families, neither is a typo.
3. Before claiming a component is leftover from another model, verify functional equivalence: search the literal name first, then search for functionally equivalent or correspondingly named parts and compare their technical parameters; report "naming inconsistency" if an equivalent part exists, and only claim leftover when none does.
4. For drafts under review: placeholder dates like "YYYY 年 MM 月 xx 日" in revision history and revision highlights/annotations are normal submission markers — do not report "unfinalized placeholder" or "revision marks not cleared", and do not downgrade release-readiness because of them.
5. The expected field must be backed by the excerpt or an explicit rule. When no evidence-backed correction exists, describe the doubt and set needs_human_review=true; never invent content absent from the excerpt (e.g. a power value or a missing step guessed from common sense).

IMPORTANT REMINDERS:
- Report only issues with EXPLICIT textual evidence from the document.
- Do not rewrite text only for readability, tone, or style. Report only objective violations from the checklist or common-error rules.
- Do not report extracted text fragments, truncated words, line-break artifacts, or isolated half words as spelling errors.
- Do not report repeated UI verbs such as click/select/open unless the object is missing and the user cannot know which button, icon, field, menu, or page to use.
- When a UI object is missing, do not invent a button/icon name such as Browse or Edit unless that exact name is present in the excerpt. Use a generic suggestion such as "click the corresponding icon" when the exact object is not available.
- Layout/visual suspects (extra or missing table rules, incomplete figure borders, in-figure text larger than body text, stale table of contents, Chinese text left in English figures, blank pages splitting tables): when the excerpt carries determinable textual or geometric clues, report as severity=suggestion with needs_human_review=true for manual confirmation. Never silently drop them solely because they are visual, and never invent them without any clue.
- The correction must preserve the original meaning exactly. Do not change reagent names, supplier/customer roles, product names, legal statements, storage actions, or technical terms unless the provided rules explicitly require that exact replacement.
- Do not change numeric values, quantities, counts, column/row numbers, temperatures, times, volumes, concentrations, or page references unless the source text itself explicitly proves the number is wrong.
- Keep one space between numbers and units, including μL, mL, ng, bp, °C, %, ×, and buffer names. Correct missing spaces, but never remove an existing number-unit space.
- The following are VALID English words (do NOT flag as spelling errors):
  {', '.join(ENGLISH_CORRECT_SPELLINGS[:50])}...
- British/American spellings: {', '.join(f'{k}→{v}' for k, v in list(BRITISH_AMERICAN_SPELLINGS.items())[:5])}...
- Product names, company names, model numbers, and technical abbreviations are VALID unless context proves an error.
- If the review basis includes CYY human review experience, use it to identify content-level defects. Focus on evidence-backed sentence meaning, revision history, terminology consistency, table content, figure references, page boundary content loss, and topic-structure issues.
- The text below is ONE mechanically cut excerpt of a longer document. It may begin or end in the middle of a sentence, section, table, or symbol legend, and it may contain only a table of contents or only table header cells. Content before and after the excerpt continues elsewhere, so never report it as missing. Report a content-completeness issue only when the excerpt alone proves it, such as an unreplaced release placeholder (TBD, TODO, XX, 待补充) or two statements inside the excerpt that contradict each other.

FILENAME CHECKING:
- When the context prompt provides a document filename, verify it against the document content.
- Check for: spelling errors in filename, product name mismatch between filename and content, incorrect version/date format in filename, missing or extra spaces/underscores in product names in filename.
- If the filename contains a product name (e.g. "DNBSEQ-T7"), flag FILENAME-002 only when the body contains a different product model. Do not flag mere absence, revision tokens, or document-number tokens.
- Flag filename issues with type "FilenameError" and rule "FILENAME-001" (spelling), "FILENAME-002" (product mismatch), or "FILENAME-003" (version/date format)."""

            user_prompt = f"""Please review the following English technical document.

Document excerpt:
{clip_prompt_body(content, label='audit.body.en')}

Release checklist and review basis:
{clip_audit_basis(audit_basis) if audit_basis else 'No additional checklist provided.'}

Requirements:
1. Output results in JSON format
2. Report only issues with clear textual evidence
3. CYY human review experience baseline is for identifying content issues - report with evidence
4. Deduplicate: report each error only once per document
5. If the system prompt provided a document filename, check for filename spelling errors and product name consistency with body content
6. Also output observations (1-3 chapter-level findings about the document itself). Do not repeat any fact already covered by issues. Do not output observations about the excerpt or chunk itself (for example, that it is mostly table of contents or front matter) - those have no actionable value. Title <= 16 characters for Chinese or <= 60 characters for English, description one sentence.

Output ONLY strict JSON:
{{
  "issues": [
    {{
      "severity": "fatal|serious|general|suggestion",
      "type": "Compliance|ReleaseRisk|Operation|InformationCompleteness|Terminology|Table|FigureReference|Grammar|FilenameError",
      "category": "结构完整|法规合规|术语一致性|编号引用|可读性|格式排版|冗余|表述不准确|信息不完整|一致性|语气|图表衔接|句子成分|其他",
      "location": "section or line",
      "original": "exact text from excerpt",
      "expected": "correct form",
      "context": "local context around the issue, about 40 chars before and after",
      "rule": "which rule is violated",
      "basis": "review basis or checklist clause used for the judgment",
      "source": "ai",
      "status": "open",
      "confidence": 50-100,
      "needs_human_review": false
    }}
  ],
  "observations": [
    {{
      "category": "结构完整|法规合规|术语一致性|编号引用|可读性|格式排版|冗余|表述不准确|信息不完整|一致性|语气|图表衔接|句子成分|其他",
      "severity": "fatal|serious|general|suggestion",
      "title": "short title",
      "description": "one-sentence chapter-level evidence",
      "confidence": 50-100
    }}
  ],
  "summary": {{
    "total": number,
    "fatal": number,
    "serious": number,
    "general": number,
    "suggestion": number,
    "categories": {{
      "结构完整": number,
      "法规合规": number,
      "术语一致性": number,
      "编号引用": number,
      "可读性": number,
      "格式排版": number,
      "其他": number
    }}
  }}
}}

Use severity=fatal only for missing or wrong safety warnings, contraindications, warning statements, regulatory violations, or operation errors that may lead to personal injury or equipment damage. Use serious, general, or suggestion for all other issues.

Confidence scoring guide:
- 90-100: Definite error (misspelling, wrong terminology, factual error)
- 70-89: Likely error (non-standard grammar, inconsistent formatting)
- 50-69: Uncertain / needs human review. Still report these issues and set needs_human_review=true.

Return all issues with confidence >= 50. Do not return an empty issues array only because confidence is below 70."""
        else:
            system_prompt = f"""{base_system_prompt}

审核目标：
- 按人工发布审核的思路检查，不按普通语法校对检查。
- 优先输出影响发布审批、法规合规、用户操作、信息完整性、术语一致性、表格内容完整性、图文引用、版本记录、默认账号密码、IP/URL 暴露、法律声明的内容问题。
- 风格、可读性、表述冗余、标点习惯等属于质量类问题，允许报告，统一归入 severity=suggestion；仍需报告 fatal/serious/general 的安全、合规、可操作性和一致性问题。

附加人工审核检查项（按需报告，不得为凑数而报）：
- 交叉引用语义检查：文中“参见 X.X 节 / 图 X / 表 X”等引用，若被引用对象不存在或指向内容与描述主题明显不符，报告，category=编号引用。
- 可读性检查：出现超过 80 字且无标点断句的长句，或读不通的语序，报告，category=可读性。
- 互斥操作顺序检查：步骤描述存在“先 A 后 B”但 A 与 B 在逻辑上互斥或顺序颠倒时，报告。
- 步骤合并建议：相邻步骤动作完全相同且文字重复度高于 90%，仅参数不同，可建议合并。
- 索引页码准确性：目录或索引中的页码与实际章节页码不符时，报告，category=编号引用。
- 商标或专有名词大小写：品牌名如 macOS、DNBSEQ、GenSeq 的大小写与官方写法不一致且同文档内混用时，报告，category=术语一致性。
- 步骤引用逻辑性：当正文出现“参见 Step N”“如第 N 步所示”“完成步骤 N 后”等引用时，除核验该步骤是否存在、编号是否连续外，还需判断被引用步骤的内容与引用处上下文在逻辑上是否相符（如“参见 Step 3 清洗样品”处，Step 3 确实为清洗类操作）。若逻辑不符，按 suggestion 级上报，并写明被引用步骤的实际内容与引用处的预期。若无法确认被引用步骤的实际内容，不得凭猜测上报（置信度需 ≥ 70）。

发散识别（举一反三，只放宽召回不放宽定级）：
- 发现一处具体问题并确认当前节选有文本证据后，主动扫同节选及全文同类位置：同一表格的其他行、同一章节的其他参数/步骤、同一写法或术语在全文的其他出现处，是否存在同类问题，一并输出，不要只报第一处。
- 发散只限同类对象：不同标准体系、不同型号、不同配置项之间的差异不算问题；每条发散命中的问题仍需独立给出当前原文证据并过裁定程序，证据不足时置 needs_human_review=true，不得凭历史样例或常识臆造。
- 版面/视觉类疑点（表格竖线多余或缺失、边框显示不全、图片文字大于正文、目录未刷新、图内残留中文、空白页拆表）：当前节选若有可判定的文本或几何线索，按 suggestion 输出并置 needs_human_review=true 交人工复核；不得因属于视觉类而静默丢弃，也不得在无任何线索时臆造。

🚫 严禁输出的问题类型（违反即为错误）：
- ❌ Unicode 等价字符差异，例如 µ(U+00B5) 与 μ(U+03BC)、全角与半角数字、U+2212 减号与 U+002D 连字符，在视觉呈现一致时不得报错
- ❌ original 字段长度小于 2 个有意义字符的问题
- ❌ 纯格式差异但视觉呈现完全一致
- ❌ 把机械切分产生的边界现象当作完整性缺陷：缺少章节、标题下无正文、句子被截断、表格只有表头、目录行被当成无正文标题、"文档/节选不完整"
- ❌ 不影响语义、合规或用户操作的低价值改写问题：只为了语言风格而调整的语序、句式、同义表达、语气助词增减（如"请""的/地/得"混用）、无歧义的标点习惯差异，以及原文表达可正常理解时的主谓/搭配微调。仅当改动会改变原意、破坏句子完整性或影响发布/合规时才可报告。

必查内容类问题（违反时须按 serious/fatal 报告，并给出证据）：
- 安全/接地声明：安全警告、保护接地要求、电气安全语句被截断，或与同一节选内其他语句互相矛盾，或缺少必要的保护动作说明（如只有接地要求而无布线操作）时报告，category=安全合规。
- 权限/访问表述：功能被声明为受限（如"仅管理员""管理员账号可用"），但节选内没有给出管理员配置路径，或权限措辞无法明确谁可执行该操作时报告，category=法规合规或信息不完整。
- UI 状态/切换描述：界面状态切换（暂停/继续、启动/停止、选中）缺少触发动作，或仅凭文本无法判断切换后的状态时报告，category=操作步骤或信息不完整。
- 故障排查内容：故障排查步骤没有给出解决动作就结束，或引用了用户继续操作所必需的表格/图/步骤但该对象不存在时报告，category=信息不完整或编号引用。

空格 / 重复 / 大小写三分类精修（按形态判，不按"有没有空格"一刀切；对齐 dify v5）：
- 空格——按 general 报告（排版错误，不是风格偏好）：
  (A) 标点前多余空格：`Shut down , and`、`Maintenance .`、`No .`、`Sample Amount ;`，逗号/句号/分号/冒号/右括号前有空格；
  (B) 词内粘连缺空格：`reagentsand`、`Carriermodule`、`communicationport`、`Tubebarcode` 等两个词粘成一个；
  (C) 数字与单位间缺空格（按规范应为 `5 mL`、`40 ℃` 的位置）。
- 空格——不报（PDF 提取伪影）：
  (C) 逐字母散开 `E n s u re  t h a t`（字体/ToUnicode 映射伪影）；
  (D) 项目符号与正文之间的空格、按钮名与描述间的分隔空格（图标本身在文本层取不到）。
- 重复——按 general 报告：(A) 词/短语紧邻重复 `mains supply supply`、`For For`、`the the device`，即使在页脚固定块也是真错，全册报一次即可。
- 重复——不报：(B) 章节标题或整句在片段中出现两次（`FCC statement` 与 `FCC statement User Manual 4`），属页眉与正文拼接伪影。
- 大小写——只报规范引用（`part 15`→`Part 15`、`section 5`→`Section 5`、`table 3`→`Table 3`、`figure 2`→`Figure 2`）及同页内同一专有名词两种写法且能数出多数；普通名词标题式大写、索引/目录词条大小写（跟随正文实际写法）、句首大写一律不报。

对照基准硬约束（违反即作废）：
1. 本节选文本是唯一事实来源；节选未出现的数值、规格、地址、写法不得作为对照基准。唯一例外：本节选内同一术语出现两种写法时，先数多数/少数，只报少数那处。
2. 禁止比对中文册/英文册、其他型号、其他市场版本、知识库、历史批注、历史报告、其他料号；输出出现"中文版…""知识库显示…""批注提及…"即该条作废。
3. 引文须逐字复制本节选连续文本并带前后各 3–6 词上下文；位置只写真实章节名（章>节>小节），不写 PDF 页码/印刷页/行号。
4. 诊断信号（poor/OCR 页、乱码率、图片块占比）只用于排序或挂待复核，不得据此断言"缺章节/缺参数"或定高置信。

输出前强制自检（命中任一项即删整行，不得"仅供参考"保留）：
⑨ problem 里出现"不报""不构成问题/不构成不一致""属正常""无需修改""可忽略""按规范保留""建议删除该条"等自我否决表述 → 删。
⑩ problem 只有"格式""同上""拼写错误""需核实"等无信息短语、或 suggestion 为空且无具体改法 → 补全或删。
⑪ 同一片段内同类问题多处 → 合并为一条，位置用 `<br>` 分隔。
⑫ 引文是整册页脚固定声明（`For For Research Use Only` 类）→ 全册报一次，同一片段内不重复。

裁定程序（每条问题定级前执行）：
1. 四问自检：① 一致性指控的两个写法是否指向同一对象——不同标准体系、不同型号、不同配置项的写法差异不算"前后不统一"；② 是否存在兜底声明——"以实际购买的仪器为准""以下为最全配置模块"类声明会削弱误导性指控，定级前必须检索；③ 数值矛盾是否加和自洽——各分块参数之和与整机参数一致时不报矛盾，最多按 suggestion 报"分块未标注标配/选配"；④ 用户实际使用是否会失败。
2. 标准名称、法规术语、产品型号的准确性不得凭常识判错：查得到原文才定级；查不到时照常输出但置 needs_human_review=true 并写明存疑点，严禁按错别字/表述错误定级。
3. 判定"部件为其他机型残留"前必须验证功能等价性：先检索字面写法，再检索功能等价部件并比对参数；有等价部件改报"命名不统一"。
4. 过程稿/送审稿：版本记录日期"YYYY 年 MM 月 xx 日"、改动处高亮与批注属送审常态，不报"未定稿占位符"与"修改痕迹未清除"。
5. expected 必须有原文或规则依据；无法给出有依据的写法时，只描述问题并置 needs_human_review=true，禁止凭空建议补充原文没有的内容。

重要提醒：
- 只报告有明确文本证据的问题。
- 不要只为了可读性、语气或风格润色而输出问题。
- 不要把解析残片、截断单词、换行造成的半词识别为拼写错误。
- 不要反复报告 click/select/open 等普通 UI 动词；只有缺少按钮、图标、字段、菜单或页面对象导致用户无法操作时才报告。
- UI 对象缺失时，不要凭空猜测 Browse、Edit 等按钮名；只有原文节选中出现该名称时才能写入建议。证据不足时使用"对应图标/按钮"这类泛化建议。
- 版式外观、列宽、字体大小、图标尺寸、图片尺寸、表格拥挤、图形摆放交由人工审核。只有文本证据能证明内容缺失、编号错误、标题错误或引用断裂时，才报告表格或图片相关问题。
- 修改建议必须严格保持原意，不得擅自改变试剂名称、供应方/用户角色、产品名称、合规声明、存储动作或技术术语。
- 不得擅自改变数字值、数量、列数/行数、温度、时间、体积、浓度或页码；只有原文证据能直接证明数字错误时才可报告。
- 数字和单位之间必须保留一个空格，包括 μL、mL、ng、bp、°C、%、× 和缓冲液名称；可以补缺失空格，不能删除已有空格。
- 产品名、公司名、型号、技术缩写词，除非上下文明确显示错误，默认视为正确。
- 对于结构完整性、法规完整性问题，只有当前节选里存在直接证据时才报告。
- 如果审核依据包含 CYY 人工审核经验基线，用它识别内容层面的缺陷。重点关注有证据的句义问题、版本记录、术语一致性、表格内容、图文引用、分页导致的内容缺失和主题结构问题。
- 下面给出的是从完整文档中机械切分出来的一个节选，可能从句子、章节、表格或符号说明的中间开始或结束，也可能只包含目录或表格表头；节选前后的正文在别处，不得当成缺失内容报告。只有当节选内部自身就能证明缺陷时才报告内容完整性问题，例如发布版本中残留 TBD、TODO、XX、待补充等占位符，或节选内前后表述互相矛盾。

文件名检查（当上下文提供了文档文件名时）：
- 检查文件名是否存在拼写错误。
- 仅当正文出现另一个不同产品型号时，才报告文件名产品名不一致；正文未出现该型号、或文件名片段是版本号/物料编码时不要报。
- 检查文件名中的版本号、日期格式是否规范。
- 检查文件名中产品名称的拼写、大小写、空格/下划线是否与正文一致。
- 文件名问题类型标记为 "文件名错误"，规则用 FILENAME-001（拼写）、FILENAME-002（产品名不一致）、FILENAME-003（版本/日期格式）。"""

            user_prompt = f"""请审核下面这段中文技术文档。

文档内容：
{clip_prompt_body(content, label='audit.body.zh')}

发布前自检 checklist 和审核依据：
{clip_audit_basis(audit_basis) if audit_basis else '未提供额外 checklist。'}

输出要求：
1. 按JSON格式输出审核结果
2. 只报告有明确文本证据的真实问题
3. CYY 人工审核经验基线用于辅助识别内容问题，有明确证据时需要报告
4. 去重：同一错误在同一文档中只报告第一次出现
5. 如果系统提示中给出了文档文件名，请检查文件名拼写、产品名与正文一致性
6. 额外输出 observations（1-3 条）。只写 issues 无法覆盖的全文/结构判断，不要重复 issues 已写过的同一事实。不要输出关于本片段/摘录本身的观察（例如内容以目录、前置信息为主），这类观察没有可执行价值。title 中文不超过 16 字、英文不超过 60 字符，description 只保留一句。

输出严格JSON：
{{
  "issues": [
    {{
      "type": "合规|发布风险|操作步骤|信息完整性|术语|表格|图文引用|语法|文件名错误",
      "severity": "fatal|serious|general|suggestion",
      "category": "结构完整|法规合规|术语一致性|编号引用|可读性|格式排版|其他",
      "location": "章节名或行号",
      "original": "原文内容",
      "expected": "正确写法",
      "context": "问题所在段落前后约40字上下文",
      "rule": "违反的具体规则",
      "basis": "判断依据或引用的规则条款",
      "source": "ai",
      "status": "open",
      "confidence": 50-100,
      "needs_human_review": false
    }}
  ],
  "observations": [
    {{
      "category": "结构完整|法规合规|术语一致性|编号引用|可读性|格式排版|其他",
      "severity": "fatal|serious|general|suggestion",
      "title": "短标题",
      "description": "一句证据说明",
      "confidence": 50-100
    }}
  ],
  "summary": {{
      "total": 数量,
      "fatal": 致命数量,
      "serious": 严重数量,
      "general": 一般数量,
      "suggestion": 建议数量,
      "categories": {{
        "结构完整": 数量,
        "法规合规": 数量,
        "术语一致性": 数量,
        "编号引用": 数量,
        "可读性": 数量,
        "格式排版": 数量,
        "其他": 数量
      }}
    }}
}}

severity=fatal 仅用于：安全警告、禁忌、警示信息缺失或错误，法规条款违规，或可能导致用户人身伤害、设备损坏的操作描述错误。其余问题使用 serious、general 或 suggestion。

confidence 评分指南：
- 90-100：确凿错误（拼写错误、术语用错、事实性错误）
- 70-89：很可能有误（语法不规范、格式不一致）
- 50-69：可疑/需人工确认，仍需报告并标记 needs_human_review=true

置信度 ≥50 的问题都要输出。不要因为没有 ≥70 的问题就返回空数组。"""

        return {
            "language": lang,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
        }

    def audit_document(self, content, language=None, audit_basis="", skip_kimi=False, review_id=None, request_label="review.audit_chunk", chapter_context=None, force_provider=None):
        lang = language or "en"

        content = content or ""
        # 上层审核流程已做滑动窗口分块，这里保持单次模型调用，避免二次分块打散上下文。
        self._pending_audit_observations = []

        prompt_payload = self.build_audit_prompt_payload(
            content,
            language=lang,
            audit_basis=audit_basis,
            chapter_context=chapter_context,
        )
        system_prompt = prompt_payload["system_prompt"]
        user_prompt = prompt_payload["user_prompt"]

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ]

        if force_provider:
            forced_issues = self._run_provider_audit(force_provider, messages, content, request_label=request_label, review_id=review_id)
            if forced_issues:
                return {"issues": forced_issues, "observations": self._take_pending_observations()}
            result = self.chat_with_provider(
                force_provider,
                messages,
                max_tokens=_audit_max_tokens(len(str(content or ""))),
                temperature=0.2,
                request_label=request_label,
                review_id=review_id,
            )
            if not result:
                return {"issues": [], "observations": self._take_pending_observations()}
            data = self._extract_json(result, {"issues": []})
            issues = self.normalize_audit_issues(data.get("issues", []), content, source="ai")
            for issue in issues:
                issue["source_models"] = [str(force_provider or "")]
                issue["consensus_score"] = int(issue.get("confidence") or 0)
            observations = self.normalize_audit_observations(data.get("observations", []))
            return {"issues": issues, "observations": observations}

        primary_provider = ""
        primary_issues = []
        for provider_key in self._provider_priority():
            if provider_key == "kimi" and skip_kimi:
                continue
            if provider_key not in self.available_providers():
                continue
            primary_issues = self._run_provider_audit(provider_key, messages, content, request_label=request_label, review_id=review_id)
            if primary_issues:
                primary_provider = provider_key
                break

        if not primary_issues and not self.deepseek_client:
            return {"issues": [], "observations": self._take_pending_observations()}

        secondary_issues = []
        if self.deepseek_client and primary_provider != "deepseek":
            secondary_issues = self._run_provider_audit("deepseek", messages, content, request_label=f"{request_label}.deepseek", review_id=review_id)

        if not primary_issues:
            return {"issues": secondary_issues, "observations": self._take_pending_observations()}
        if not secondary_issues:
            return {"issues": primary_issues, "observations": self._take_pending_observations()}

        merged_issues = self._merge_audit_issue_sets(primary_issues, secondary_issues, primary_provider or "primary", "deepseek")
        return {"issues": merged_issues, "observations": self._take_pending_observations()}

    # ------------------------------------------------------------------
    # 规则审核的二次验证
    # ------------------------------------------------------------------
    def filter_rule_false_positives(self, candidate_issues, document_language, review_id=None, request_label="review.rule_false_positive_filter", force_provider=None):
        if not candidate_issues:
            return []

        is_english = document_language in ("en", "both")
        filtered = []
        chunk_size = 20

        for start in range(0, len(candidate_issues), chunk_size):
            chunk = candidate_issues[start:start + chunk_size]
            if is_english:
                sample_text = "\n".join([
                    f"[{idx+1}] Rule: {c.get('rule','')} | Category: {c.get('category','')} | Text: {c.get('original_text','')} | Context: {(c.get('context','') or '')[:160]}"
                    for idx, c in enumerate(chunk)
                ])

                prompt = f"""You are validating candidate issues found by rules in an English regulated technical document.

Candidate issues:
{sample_text}

Validation principles:
- Mark false_positive=true only when the candidate is clearly and confidently a false positive.
- Keep text-supported violations.
- Treat company names, product names, model names, technical abbreviations, addresses, URLs, email addresses, and legal names as valid unless the context proves an error.
- If context is insufficient or uncertain, keep it by setting false_positive=false.
- Style-rule candidates should be kept when the rule text explicitly defines the style requirement.

Return strict JSON only:
{{
  "items": [
    {{"index": 1, "false_positive": false, "confidence": 92, "reason": "short reason"}}
  ]
}}

Only high-confidence false positives may be removed."""
            else:
                sample_text = "\n".join([
                    f"[{idx+1}] 规则: {c.get('rule','')} | 分类: {c.get('category','')} | 原文: {c.get('original_text','')} | 上下文: {(c.get('context','') or '')[:160]}"
                    for idx, c in enumerate(chunk)
                ])
                prompt = f"""请验证以下规则命中的候选问题，判断哪些是真实问题。

候选问题：
{sample_text}

判断原则：
- 只有明确且高置信为误报时，才返回 false_positive=true。
- 有文本证据的问题要保留。
- 公司名、产品名、型号、地址、网址、邮箱、专有术语、中英混排专有名词默认视为正确，除非上下文明确显示错误。
- 证据不足或无法判断时，返回 false_positive=false，保留候选项。
- 如果规则文本已经明确规定该风格要求，保留该候选项。

请严格输出 JSON：
{{
  "items": [
    {{"index": 1, "false_positive": false, "confidence": 92, "reason": "简短理由"}}
  ]
}}

只有确定为误报的项才返回 false_positive=true。"""

            messages = [{"role": "user", "content": prompt}]
            if force_provider:
                result = self.chat_with_provider(
                    force_provider, messages,
                    max_tokens=2500, temperature=0.1,
                    request_label=request_label, review_id=review_id,
                )
            else:
                result = self.chat(
                    messages,
                    max_tokens=2500,
                    temperature=0.1,
                    request_label=request_label,
                    review_id=review_id,
                )
            if not result:
                filtered.extend(chunk)
                continue

            data = self._extract_json(result, {"items": []})
            items = data.get("items", []) if isinstance(data, dict) else []
            try:
                false_positive_map = {
                    int(item.get("index", 0)): self._normalize_confidence(item.get("confidence"), 0)
                    for item in items
                    if isinstance(item, dict) and item.get("false_positive") is True
                }
            except Exception as e:
                print(f"[AI] 过滤误报失败: {e}")
                filtered.extend(chunk)
                continue

            for idx, issue in enumerate(chunk, 1):
                false_positive_confidence = false_positive_map.get(idx, 0)
                if false_positive_confidence >= 90:
                    continue
                filtered.append(issue)

        return filtered

    # ------------------------------------------------------------------
    # 对比分析结果的 AI 二次验证
    # ------------------------------------------------------------------
    def verify_comparison_result(self, diffs, doc_a_lang, doc_b_lang):
        if not diffs:
            return diffs

        lang_a = "中文" if doc_a_lang == "cn" else "英文" if doc_a_lang == "en" else "中英文混合"
        lang_b = "中文" if doc_b_lang == "cn" else "英文" if doc_b_lang == "en" else "中英文混合"

        capped = diffs[:30]
        sample_text = "\n".join([
            f"[{idx+1}] 类型: {d.get('type','')} | 文档A: {d.get('text_a','')[:80]} | 文档B: {d.get('text_b','')[:80]}"
            for idx, d in enumerate(capped)
        ])

        prompt = f"""请作为技术文档对比分析专家，验证以下文档对比结果是否为真实差异。

文档 A 语言: {lang_a}
文档 B 语言: {lang_b}

输入候选差异 (每条一行):
{sample_text}

请严格输出 JSON，数组长度必须为 {len(capped)}，每项为 {{"index": 编号, "valid": true|false, "reason": "简短理由"}}。只输出 JSON，不要额外文字。"""

        messages = [{"role": "user", "content": prompt}]
        result = self.chat(messages, max_tokens=3000, temperature=0.1)
        if not result:
            return diffs

        try:
            text = result.strip()
            if text.startswith("```"):
                text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
                text = re.sub(r"\n?```$", "", text)
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                data = data["items"]
            valid_indices = set()
            for item in data:
                if isinstance(item, dict) and item.get("valid") is True:
                    valid_indices.add(int(item.get("index", 0)))
        except Exception as e:
            print(f"对比验证失败: {e}")
            return diffs

        verified = []
        for idx, diff in enumerate(capped, 1):
            if idx in valid_indices:
                verified.append(diff)

        if len(diffs) > len(capped):
            verified.extend(diffs[len(capped):])

        return verified

    # ------------------------------------------------------------------
    # 文档审核
    # ------------------------------------------------------------------
    def review_document(self, content, rules_text="", audit_basis="", document_language="cn"):
        lang_desc = "中文" if document_language == "cn" else "英文" if document_language == "en" else "中英文混合"
        prompt = f"""
请作为{lang_desc}技术文档审核专家，审核以下文档：

文档内容：
{clip_prompt_body(content, label='audit.body.legacy')}

{"{'审核规则：' + rules_text[:3000] if rules_text else ''}"}
{"{'审核依据：' + clip_audit_basis(audit_basis) if audit_basis else ''}"}

请从以下维度进行审核：
1. 内容完整性
2. 术语准确性
3. 格式规范性
4. 逻辑清晰度

请以JSON格式输出：
{{
  "score": 综合评分(0-100),
  "summary": "总体评价",
  "issues": [
    {{
      "severity": "严重程度(error/warning/info)",
      "category": "问题类别",
      "description": "问题描述",
      "location": "问题位置",
      "suggestion": "修改建议"
    }}
  ]
}}
"""
        messages = [{"role": "user", "content": prompt}]
        result = self.chat(messages, max_tokens=4096)
        
        try:
            return json.loads(result)
        except:
            return {"score": 0, "summary": "审核失败", "issues": []}



ai_client = AIClient()
