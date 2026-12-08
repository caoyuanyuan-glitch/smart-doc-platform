#!/usr/bin/env python3
"""全量评测（参数化前缀）。python eval_all.py before|after"""
import glob, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(os.path.dirname(HERE))
TAG = sys.argv[1] if len(sys.argv) > 1 else "before"

mp = json.load(open(os.path.join(HERE, "review_map_%s.json" % TAG), encoding="utf-8"))
summary = []
skipped = []
for x in mp:
    rvid = x.get("ai_review_id")
    if not rvid:
        print("SKIP no review", x.get("num"), flush=True)
        skipped.append({"num": x.get("num"), "reason": "no_review_id"})
        continue
    # 审核未完成（failed/cancelled）的样本必须排除，不得用残留 issue 参与 recall 统计。
    # 2026-12-02 修正：rep_b 的 0956 审核 failed，却仍被计入，造成指标污染。
    if x.get("excluded_from_eval") or x.get("ai_status") not in (None, "completed"):
        print("SKIP not completed", x.get("num"), x.get("ai_status"), flush=True)
        skipped.append({"num": x.get("num"), "reason": "audit_%s" % x.get("ai_status")})
        continue
    num = x["num"]
    cands = [f for f in glob.glob(os.path.join(HERE, "human_*.md")) if num in os.path.basename(f)]
    if not cands:
        print("SKIP no baseline", num, flush=True)
        continue
    print("EVAL", rvid, num, flush=True)
    r = subprocess.run(
        [sys.executable, "-W", "ignore", "scripts/evaluate_review.py",
         "--review-id", str(rvid), "--human-baseline", cands[0]],
        cwd=BACKEND, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": BACKEND},
    )
    try:
        d = json.loads(r.stdout)
    except Exception:
        print("  ERR", r.stderr[:300], flush=True)
        continue
    hb = d.get("human_baseline") or {}
    rec = {
        "num": num, "doc_id": x["doc_id"], "review_id": rvid,
        "degraded": x.get("degraded"), "ai_calls": x.get("ai_calls", 0),
        "issue_total": d.get("total"), "human_total": hb.get("human_total"),
        "loose_matched": hb.get("matched"), "loose_missed": hb.get("missed"),
        "loose_unmatched": hb.get("unmatched_issue_count"),
        "loose_precision_num": hb.get("matched_issue_count"),
        "strict_matched": hb.get("strict_matched"),
        "strict_missed": hb.get("strict_missed"),
        "strict_unmatched": hb.get("strict_unmatched_issue_count"),
    }
    summary.append(rec)
    json.dump(d, open(os.path.join(HERE, "raw_%s_%s.json" % (TAG, rvid)), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("  issues", rec["issue_total"], "human", rec["human_total"],
          "loose", rec["loose_matched"], "strict", rec["strict_matched"], flush=True)

summary.sort(key=lambda r: r["num"])
tp = sum(int(r["strict_matched"] or 0) for r in summary)
fn = sum(int(r["strict_missed"] or 0) for r in summary)
fp = sum(int(r["strict_unmatched"] or 0) for r in summary)
lt = sum(int(r["loose_matched"] or 0) for r in summary)
lh = sum(int(r["human_total"] or 0) for r in summary)
lp = sum(int(r["loose_precision_num"] or 0) for r in summary)
li = sum(int(r["issue_total"] or 0) for r in summary)

normal = [r for r in summary if not r.get("degraded")]
degraded = [r for r in summary if r.get("degraded")]

def agg(rows):
    t = sum(int(r["strict_matched"] or 0) for r in rows)
    f_ = sum(int(r["strict_missed"] or 0) for r in rows)
    p_ = sum(int(r["strict_unmatched"] or 0) for r in rows)
    ltt = sum(int(r["loose_matched"] or 0) for r in rows)
    lhh = sum(int(r["human_total"] or 0) for r in rows)
    return {
        "docs": len(rows), "human": lhh, "loose_tp": ltt,
        "loose_recall": round(ltt / max(lhh, 1), 4),
        "strict_recall": round(t / max(t + f_, 1), 4),
        "strict_precision": round(t / max(t + p_, 1), 4),
    }

overall = {
    "tag": TAG, "doc_count": len(summary),
    "skipped_docs": skipped,
    "human_total": lh, "issue_total": li,
    "loose_recall": round(lt / max(lh, 1), 4), "loose_tp": lt,
    "loose_precision": round(lp / max(li, 1), 4), "loose_precision_num": lp,
    "strict_recall": round(tp / max(tp + fn, 1), 4),
    "strict_precision": round(tp / max(tp + fp, 1), 4),
    "strict_f1": round(2 * (tp / max(tp + fp, 1)) * (tp / max(tp + fn, 1)) /
                       max((tp / max(tp + fp, 1)) + (tp / max(tp + fn, 1)), 1e-9), 4),
    "tp": tp, "fn": fn, "fp": fp,
    "normal": agg(normal), "degraded": agg(degraded),
    "per_doc": summary,
}
json.dump(overall, open(os.path.join(HERE, "eval_all_%s.json" % TAG), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("OVERALL", json.dumps({k: v for k, v in overall.items() if k != "per_doc"}, ensure_ascii=False), flush=True)
