#!/usr/bin/env python3
"""全量 12 对审核跑批（参数化前缀）。

用法:
  python run_all.py before     -> review_map_before.json
  python run_all.py after      -> review_map_after.json
"""
import json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:8000/api"
T = open(os.path.join(HERE, "token.txt"), encoding="utf-8").read().strip()
HDR = {"Authorization": "Bearer " + T}
TAG = sys.argv[1] if len(sys.argv) > 1 else "before"


def req(method, url, timeout=120):
    r = urllib.request.Request(url, data=b"", method=method, headers=HDR)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def ai_status(rvid):
    """读 progress 里的 ai_degraded / calls"""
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


mp = json.load(open(os.path.join(HERE, "review_map_all12.json"), encoding="utf-8"))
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
    rec = {**x, "ai_review_id": rvid, "ai_status": st, **info}
    print("   ai_degraded", info.get("degraded"), "calls", info.get("ai_calls"), flush=True)
    out.append(rec)
    json.dump(out, open(os.path.join(HERE, "review_map_%s.json" % TAG), "w", encoding="utf-8"), ensure_ascii=False, indent=2)

print("DONE", TAG, flush=True)
