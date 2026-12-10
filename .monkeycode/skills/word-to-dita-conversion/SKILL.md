---
name: word-to-dita-conversion
description: "Word/WPS、InDesign IDML、Markdown 转 DITA，以及 Markdown/CSV 互转。用于执行格式转换、生成 IME 可导入的 DITA 包、按转换规则核对结果、处理 IME 导入与 PDF 导出问题。"
---

# 格式转换与 DITA 包验收

执行本项目的格式转换任务时，先读取 `.monkeycode/docs/word-to-dita-conversion-rules.md`，按其中的共用规则和源格式差异处理。

## 输入确认

- 源文件：`.docx`、`.wps`、`.idml`、`.md`、`.markdown`、`.csv`，或包含 IDML 的 `.zip`；旧版 `.doc` 需先另存为 `.docx` 或 `.wps`。
- 目标格式：DITA、Markdown ZIP、CSV；CSV 源仅转 Markdown。
- 参考模板：IME 导出的 DITA `.zip`，仅 DITA 目标使用。
- 配图资产：IDML 的 `Links` 包，或 Word 的配图 zip/图片。Word 配图按文件名中的图号替换正文图片，文件名保留源名。

## 工作流

1. 读取转换规则，确认源格式、目标格式、模板和配图资产。
2. 通过前端「格式转换」或后端转换接口执行，保留任务 ID、输出 zip 和验证报告。
3. 用 `backend/tools/verify_word_to_dita_package.py <zip> --pretty` 做包级验收。
4. 将输出包与源文档逐条核对，不能只检查文件是否存在。
5. 发现违规项时按严重程度列出：阻断导入、内容丢失/错位、格式不一致、可读性问题。
6. 交付时同时给出输出包路径、验收结果和未解决问题。

## 重点核对

- 主题类型与编号：封面 `sCoverTopic`，章级 `chapterTopic`，其余 `sDitaTopic` + `DTO`。
- 标题：只按 Word 标题样式和既定启发式拆 topic；编号步骤句、仅编号行、列表父项保持正文。
- 列表：Word `list bullet` / `list number` 样式与编号格式优先；列表项不升 topic，步骤内图片/表格/note 不打断编号。
- 表格：`w:tblHeader` 决定 `thead` 行数；表头与 `rowheader="firstcol"` 首列不写 `vf:bgcolor`，也不写 `<?Pub _cellfont?>`，否则 IME PDF 导出会丢表头。
- 图片：不写 `alt`；块图进 `<fig>`，句内按钮图标保持内联；note 图标丢弃。
- Note：`注意`→`caution`，`提示`→`tip`（用户另有要求时从其要求），列表项中的警告词不误升 note。
- 交叉引用：输出空 `<xref href cms:title/>`，页码由 IME 生成，题注不带手工编号。
- 公司名称统一为「深圳华大智造科技股份有限公司」。

## Word 配图资产

前端可同时上传 Word 源和配图 zip/图片。后端用 `_prepare_docx_pipeline_source` 按图号替换 `word/media`，并通过 sidecar 名映射保留图片源文件名。配图数量与正文图号不一致时不会替换，需在交付说明中注明。

## 回归

```bash
cd /workspace/backend && PYTHONPATH=/workspace/backend python3 -m pytest -q tests/test_convert_verify.py tests/test_convert_feedback.py tests/test_convert_dita_generation.py tests/test_convert_topicref_container.py
```

当前基线为 415 passed；`DocxHeadingDetectionTest` 的 4 个失败是缺少 `.docx` 样例导致的既有失败。

## 规则维护

用户反馈的新转换规则必须同步到规则文件、实现、测试和 `.monkeycode/MEMORY.md`，并在交付前重新跑回归。
