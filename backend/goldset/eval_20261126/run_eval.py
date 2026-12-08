#!/usr/bin/env python3
"""对每个 review 调 evaluate_review.py 对比 Tina 人工批注，汇总为 eval_summary.json。"""
import glob, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(os.path.dirname(HERE))  # .../backend

mp = json.load(open(os.path.join(HERE, "review_map.json"), encoding="utf-8"))
summary = []
for x in mp:
    rvid = x["review_id"]
    if x.get("final_status") != "completed":
        print("SKIP (not completed):", rvid, x.get("final_status"), flush=True)
        continue
    nums = [k for k in ["001187", "001394", "001396", "001397", "001408", "001409"] if k in x["name"]]
    if not nums:
        print("SKIP (no num):", x["name"], flush=True)
        continue
    bl = [f for f in glob.glob(os.path.join(HERE, "human_*.md")) if nums[0] in f]
    if not bl:
        print("SKIP (no baseline):", nums[0], flush=True)
        continue
    baseline = bl[0]
    print("EVAL", rvid, nums[0], flush=True)
    r = subprocess.run(
        [sys.executable, "-W", "ignore", "scripts/evaluate_review.py",
         "--review-id", str(rvid), "--human-baseline", baseline],
        cwd=BACKEND, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": BACKEND},
    )
    try:
        d = json.loads(r.stdout)
    except Exception:
        print("  PARSE ERR", r.returncode, r.stdout[:300], r.stderr[:300], flush=True)
        continue
    hb = d.get("human_baseline") or {}
    rec = {
        "num": nums[0],
        "name": x["name"],
        "review_id": rvid,
        "doc_id": x["doc_id"],
        "issue_total": d.get("total"),
        "human_total": hb.get("human_total"),
        "strict_recall": hb.get("strict_recall"),
        "strict_precision": hb.get("strict_precision"),
        "recall": hb.get("recall"),
        "precision": hb.get("precision"),
        "strict_matched": hb.get("strict_matched"),
        "strict_missed": hb.get("strict_missed"),
        "strict_unmatched_issue_count": hb.get("strict_unmatched_issue_count"),
        "layers": d.get("layers"),
        "document_filename": hb.get("document_filename"),
        "baseline_file": os.path.basename(baseline),
    }
    summary.append(rec)
    print("  issues", rec["issue_total"], "human", rec["human_total"],
          "strict_recall", rec["strict_recall"], "strict_precision", rec["strict_precision"], flush=True)
    # 保存每个 review 的完整原始结果
    with open(os.path.join(HERE, "raw_eval_%s.json" % rvid), "w", encoding="utf-8") as g:
        json.dump(d, g, ensure_ascii=False, indent=2)

summary.sort(key=lambda r: r["num"])
json.dump(summary, open(os.path.join(HERE, "eval_summary.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)

# 汇总 micro 指标：池化 TP/FP/FN
tp = sum(int(r["strict_matched"] or 0) for r in summary)
fn = sum(int(r["strict_missed"] or 0) for r in summary)
fp = sum(int(r["strict_unmatched_issue_count"] or 0) for r in summary)
micro_precision = tp / (tp + fp) if (tp + fp) else 0.0
micro_recall = tp / (tp + fn) if (tp + fn) else 0.0
micro_f1 = (2 * micro_precision * micro_recall / (micro_precision + micro_recall)) if (micro_precision + micro_recall) else 0.0
overall = {
    "doc_count": len(summary),
    "human_total": sum(int(r["human_total"] or 0) for r in summary),
    "issue_total": sum(int(r["issue_total"] or 0) for r in summary),
    "tp": tp, "fn": fn, "fp": fp,
    "micro_strict_recall": round(micro_recall, 4),
    "micro_strict_precision": round(micro_precision, 4),
    "micro_strict_f1": round(micro_f1, 4),
    "macro_strict_recall": round(sum(float(r["strict_recall"] or 0) for r in summary) / max(len(summary), 1), 4),
    "macro_strict_precision": round(sum(float(r["strict_precision"] or 0) for r in summary) / max(len(summary), 1), 4),
    "per_doc": summary,
}
json.dump(overall, open(os.path.join(HERE, "eval_overall.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)
print("OVERALL", json.dumps({k: v for k, v in overall.items() if k != "per_doc"}, ensure_ascii=False), flush=True)
