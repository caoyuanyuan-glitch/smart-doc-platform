#!/usr/bin/env python3
"""只跑指定的 4 份文档（参数化 tag），用于快速 A/B。

选样：1187(英/大)、1409(英/大批注)、0956(英/IVDR)、1316(中/OEM)
"""
import json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:8000/api"
T = open(os.path.join(HERE, "token.txt"), encoding="utf-8").read().strip()
HDR = {"Authorization": "Bearer " + T}
TAG = sys.argv[1] if len(sys.argv) > 1 else "fewshot"
WANT = {"1187", "1409", "0956", "1316"}


def req(method, url, timeout=120):
    r = urllib.request.Request(url, data=b"", method=method, headers=HDR)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def ai_status(rvid):
    try:
        p = req("GET", API + "/review/%s/progress" % rvid, timeout=60)
        msg = p.get("message") or ""
        try:
            m = json.loads(msg)
        except Exception:
            m = {}
        usage = (m.get("ai_usage") or {}).get("audit_chunk") or {}
        return {
            "degraded": bool(m.get("ai_degraded")),
            "reason": m.get("ai_degraded_reason", ""),
            "ai_calls": int(usage.get("calls") or 0),
            "tokens": int(usage.get("total_tokens") or 0),
        }
    except Exception:
        return {}


mp = [x for x in json.load(open(os.path.join(HERE, "review_map_all12.json"), encoding="utf-8"))
      if x["num"] in WANT]
out = []
for x in mp:
    docid, name, num = x["doc_id"], x["name"], x["num"]
    print("REVIEW %s doc=%s %s" % (TAG, docid, name[:55]), flush=True)
    url = API + "/review/%s?mode=hybrid&provider=deepseek&force=true" % docid
    try:
        rv = req("POST", url, timeout=180)
    except Exception as e:
        print("  TRIGGER ERR", str(e)[:150], flush=True)
        out.append({**x, "ai_review_id": None, "ai_status": "trigger_error", "ai_error": str(e)[:200]})
        json.dump(out, open(os.path.join(HERE, "review_map_%s.json" % TAG), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        continue
    rvid = rv.get("review_id")
    last = None
    st = "running"
    for i in range(400):
        try:
            p = req("GET", API + "/review/%s/progress" % rvid, timeout=60)
        except Exception:
            time.sleep(5)
            continue
        st = p.get("status")
        if st != last:
            print("   ->", st, p.get("progress"), flush=True)
            last = st
        if st in ("completed", "failed", "cancelled"):
            try:
                iss = req("GET", API + "/review/%s/issues" % rvid, timeout=60)
                if isinstance(iss, list):
                    print("   issues", len(iss), flush=True)
            except Exception:
                pass
            break
        time.sleep(5)
    info = ai_status(rvid)
    # 失败/取消的审核不得进入 recall 统计（2026-12-02 修正：rep_b 的 0956 审核
    # failed 却仍被 eval_all 计入，用失败前的残留 issue 污染了指标）。
    failed = st != "completed"
    out.append({
        **x, "ai_review_id": rvid, "ai_status": st, **info,
        "excluded_from_eval": failed,
        "exclusion_reason": ("audit_%s" % st) if failed else "",
    })
    json.dump(out, open(os.path.join(HERE, "review_map_%s.json" % TAG), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("   ai_degraded", info.get("degraded"), "calls", info.get("ai_calls"),
          "EXCLUDED" if failed else "", flush=True)

print("DONE", TAG, flush=True)
