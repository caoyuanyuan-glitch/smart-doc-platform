#!/usr/bin/env python3
"""评测噪声区间估计与配对比较工具。

背景：审核走 DeepSeek，temperature=0.2（ai_client.py:1699 评测可复现开关），
即便输入（chunk_size + prompt_tokens）逐项完全相同，同一文档两次运行的
issue 产出仍会不同。因此单次 A/B 的 ±3 条差异无法归因。

本工具：
1. noise   —— 用多轮同代码重复跑，报告宽松 recall 的均值/极差/标准差，
               给出「噪声区间」，用于判断某次差异是否显著。
2. compare —— 对比两个 tag 的逐文档宽松命中，标注每个差异是否超出噪声区间。
3. verify  —— 输入对比证明：逐 chunk 比对两轮的 (chunk_size, prompt_tokens)，
               若完全一致而输出不同，则差异必定来自采样而非代码。

用法：
  python eval_noise.py noise  rep_a rep_b rep_c
  python eval_noise.py compare off_default promptopt
  python eval_noise.py verify off_default promptopt
"""
import json
import os
import sqlite3
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.abspath(os.path.join(HERE, "..", "..", "..", "data", "app.db"))


def load_eval(tag):
    p = os.path.join(HERE, "eval_all_%s.json" % tag)
    if not os.path.exists(p):
        sys.exit("缺少评测产物: %s" % p)
    return json.load(open(p, encoding="utf-8"))


def load_map(tag):
    p = os.path.join(HERE, "review_map_%s.json" % tag)
    if not os.path.exists(p):
        sys.exit("缺少 review_map: %s" % p)
    return {x["num"]: x.get("ai_review_id") for x in json.load(open(p, encoding="utf-8"))}


def per_doc(tag, only=None):
    d = load_eval(tag)
    rows = {x["num"]: x for x in d["per_doc"]}
    if only:
        rows = {k: v for k, v in rows.items() if k in only}
    return rows, d


def summarize(rows):
    h = sum(int(x["human_total"]) for x in rows)
    m = sum(int(x["loose_matched"]) for x in rows)
    iss = sum(int(x["issue_total"]) for x in rows)
    st = sum(int(x["strict_matched"]) for x in rows)
    return h, m, iss, st


def parse_docs(argv):
    """从命令行取 --docs 1187,1409 形式的过滤串。"""
    docs = None
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--docs" and i + 1 < len(argv):
            docs = set(x.strip() for x in argv[i + 1].split(",") if x.strip())
            i += 2
            continue
        rest.append(argv[i])
        i += 1
    return rest, docs


def cmd_noise(tags, only=None):
    """多轮同代码重复跑 → 噪声区间。

    只在「同一批文档」之间比较：分母不同的轮次（如某轮有 failed 样本被排除）
    直接混算会得出假的极差。分母不一致时分组分别统计。
    """
    groups = {}
    for t in tags:
        rows, _ = per_doc(t, only)
        if not rows:
            continue
        nums = tuple(sorted(rows))
        groups.setdefault(nums, []).append((t, rows))

    for nums, items in groups.items():
        print("文档集：%s" % (",".join(nums)))
        print("%-16s %10s %8s %8s %8s" % (
            "tag", "loose", "recall", "issues", "strict"))
        recalls = []
        for t, rows in items:
            h, m, iss, st = summarize(rows.values())
            r = m / h if h else 0.0
            recalls.append(r)
            print("%-16s %4d/%-5d %10.4f %8d %8d" % (t, m, h, r, iss, st))
        print()
        if len(recalls) >= 2:
            mean = statistics.mean(recalls)
            sd = statistics.pstdev(recalls) if len(recalls) > 1 else 0.0
            print("  宽松 recall: 均值 %.4f  标准差 %.4f  极差 %.4f (%.2f pt)" % (
                mean, sd, max(recalls) - min(recalls),
                (max(recalls) - min(recalls)) * 100))
            print("  → 本文档集上，单次 A/B 差异小于约 %.1f pt 不能判定为代码改进。" % (
                (max(recalls) - min(recalls)) * 100))
        else:
            print("  该文档集只有 1 轮，无法估计噪声区间。")
        print()


def cmd_compare(tag_a, tag_b, only=None):
    """配对比较两个 tag，并对照噪声区间。"""
    a, da = per_doc(tag_a, only)
    b, db_ = per_doc(tag_b, only)
    common = sorted(set(a) & set(b))
    if not common:
        sys.exit("两个 tag 无共同文档")
    ha, ma, ia, sa = summarize([a[n] for n in common])
    hb, mb, ib, sb = summarize([b[n] for n in common])
    print("共同文档 %d 份，人工批注 %d 条" % (len(common), ha))
    print("%-16s %12s %10s %8s %8s" % ("tag", "宽松命中", "recall", "issues", "strict"))
    for t, m, h, iss, st in ((tag_a, ma, ha, ia, sa), (tag_b, mb, hb, ib, sb)):
        print("%-16s %4d/%-7d %10.4f %8d %8d" % (t, m, h, m / h, iss, st))
    print()
    print("%-10s %8s %8s %8s %8s" % ("num", tag_a, tag_b, "Δ", "人工"))
    for n in common:
        print("%-10s %8d %8d %+8d %8d" % (
            n, a[n]["loose_matched"], b[n]["loose_matched"],
            b[n]["loose_matched"] - a[n]["loose_matched"], b[n]["human_total"]))
    print()
    print("总 Δ = %+d 条（%.2f pt）" % (
        mb - ma, (mb - ma) / ha * 100 if ha else 0))


def cmd_verify(tag_a, tag_b):
    """输入对比证明：逐 chunk 比对 (chunk_size, prompt_tokens)。

    对齐方式：按写入顺序（id 升序）逐条配对，只比较 chunk_size>0 的真实分块。
    空 chunk（size=0）与重试记录会打断行对齐，故先过滤再配对。
    """
    if not os.path.exists(DB):
        sys.exit("找不到数据库: %s" % DB)
    c = sqlite3.connect(DB)
    ma, mb = load_map(tag_a), load_map(tag_b)

    def traces(rid):
        if not rid:
            return []
        rows = c.execute(
            'select chunk_index, chunk_size, prompt_tokens from audit_traces '
            'where review_id=? and request_label="review.audit_chunk" and chunk_size>0 '
            'order by id', (rid,)).fetchall()
        return rows

    def issues(rid):
        if not rid:
            return []
        return c.execute(
            'select category, original_text from issues where review_id=?', (rid,)).fetchall()

    print("%-10s %8s %8s %10s %10s %10s %s" % (
        "num", "块数A", "块数B", "输入全同", "issueA", "issueB", "结论"))
    for num in sorted(set(ma) & set(mb)):
        ta, tb = traces(ma[num]), traces(mb[num])
        ia, ib = issues(ma[num]), issues(mb[num])
        if not ta or not tb:
            continue
        n = min(len(ta), len(tb))
        same_input = len(ta) == len(tb) and all(
            x[1] == y[1] and x[2] == y[2] for x, y in zip(ta, tb))
        if same_input:
            verdict = "输入全同→差异必来自采样"
        else:
            diff = [(x[1], x[2], y[2]) for x, y in zip(ta, tb) if x[1] != y[1] or x[2] != y[2]]
            verdict = "输入有差异 %d 块（如 %s）" % (
                len(diff), diff[0] if diff else "")
        print("%-10s %8d %8d %10s %10d %10d %s" % (
            num, len(ta), len(tb), same_input, len(ia), len(ib), verdict))
    c.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    rest, only = parse_docs(sys.argv[2:])
    if cmd == "noise":
        cmd_noise(rest, only)
    elif cmd == "compare":
        cmd_compare(rest[0], rest[1], only)
    elif cmd == "verify":
        cmd_verify(rest[0], rest[1])
    else:
        print(__doc__)
        sys.exit(1)
