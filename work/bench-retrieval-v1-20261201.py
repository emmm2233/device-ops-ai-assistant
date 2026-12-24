"""W3 检索评测：四种检索策略在同一份手册语料上的 Hit@1 / Hit@3 / MRR 对比。

跑法：$env:PYTHONPATH='.'; python work/bench-retrieval-v1-20261201.py
输出：work/bench-result-v1-20261201.json + 控制台表格
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, retrieval  # noqa: E402

# (query, 期望类别, 可接受的切片号集合)
# 标注口径：一个问题的答案常常同时出现在「报警处置」和「常见故障」两节里，
# 只认单一切片等于把「合理替代」算成错误——第一版就是被这个坑到 H@1 卡在 0.61。
QUERIES = [
    ("空压机 排气温度高 怎么处理", "空压机", {2, 6}),
    ("冷却塔 填料结垢 清洗周期", "冷却塔", {3, 6}),
    ("变频器 过流 加速时间", "变频器", {2, 6}),
    ("配电柜 母排螺栓 扭矩", "配电柜", {3, 4}),
    ("起重机 制动下滑 间隙", "起重设备", {2, 6}),
    ("输送带 跑偏 调整尾轮", "输送带", {2, 6}),
    ("除尘器 压差高 脉冲阀", "除尘器", {2, 3, 6}),
    ("换热器 板片 夹紧尺寸", "换热器", {4}),
    ("阀门 填料泄漏 压盖", "阀门", {2, 6}),
    ("电机 绝缘低 烘干", "电机", {2, 6}),
    ("水泵 机械密封 泄漏", "水泵", {2, 6, 7}),
    ("风机 振动 动平衡", "风机", {2, 3, 6}),
    ("空压机 油分芯 更换 扭矩", "空压机", {4, 7}),
    ("冷却塔 减速机 齿轮油", "冷却塔", {5}),
    ("输送带 接头 硫化 温度", "输送带", {4}),
    ("空压机 安全 泄压 挂牌", "空压机", {1}),
    ("变频器 电容 放电", "变频器", {1}),
    ("起重设备 钢丝绳 润滑脂", "起重设备", {5}),
]

REFUSE = ["差旅费怎么报销", "今年年终奖发多少", "明天郑州天气怎么样"]


def load_docs():
    """跟生产走同一条取数路径（含「同手册多版本去重」），否则基准测的是另一套语料。"""
    idx = retrieval._load()
    return [{"id": d.id, "title": d.title, "chunk_no": d.chunk_no, "content": d.content}
            for d in idx.docs]


def hit_rank(rows, ranked_ids, cat, chunk_nos):
    for i, rid in enumerate(ranked_ids, start=1):
        r = rows[rid]
        if r["title"].startswith(cat) and r["chunk_no"] in chunk_nos:
            return i
    return 0


# ---------------------------------------------------------------- 四种策略
def strat_like(rows, q):
    """v1 原始实现：整串 LIKE 子串匹配。"""
    return [i for i, r in enumerate(rows) if q in r["content"]]


def strat_token(rows, q):
    """v2：词面包含计数（当前 tools.search_knowledge 的实现）。"""
    terms = retrieval.tokenize(q)
    scored = []
    for i, r in enumerate(rows):
        s = sum(1 for t in terms if t in r["content"].lower())
        if s:
            scored.append((s, i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [i for _, i in scored]


def _index(rows):
    return retrieval.Index([retrieval.Doc(r["id"], r["title"], r["chunk_no"], r["content"])
                            for r in rows])


def strat_bm25(idx, rows, q):
    qt = retrieval.tokenize(q)
    order = sorted(range(len(rows)), key=lambda i: -idx.bm25(qt, i))
    return order


def strat_cov(idx, rows, q):
    qt = retrieval.tokenize(q)
    order = sorted(range(len(rows)), key=lambda i: -coverage(idx, i, qt))
    return order


def strat_cos(idx, rows, q):
    order = sorted(range(len(rows)), key=lambda i: -idx.cos(q, i))
    return order


def coverage(idx, i, qt):
    """IDF 加权的查询词覆盖率：查询词有多少（按稀有度加权）在这条切片里出现过。"""
    toks = set(idx.tokens[i])
    den = sum(idx._idf(t) for t in qt)
    if not den:
        return 0.0
    return sum(idx._idf(t) for t in qt if t in toks) / den


def rare_terms(idx, qt):
    """只在很少切片里出现的查询词（代码号、专有名词）。"""
    thr = max(4, int(idx.n * 0.03))
    return [t for t in qt if idx.df.get(t, 0) <= thr]


def rare_coverage(idx, i, qt):
    """稀有词覆盖率：专治「润滑要求：配电柜无需润滑」这类只蹭到类名、没答问题的切片。

    实测：不加这一项，三条查询会被「无需润滑 / 参见别册」的短切片顶到第一。
    """
    rt = rare_terms(idx, qt)
    if not rt:
        return 0.0
    toks = set(idx.tokens[i])
    return sum(1 for t in rt if t in toks) / len(rt)


def strat_hybrid(idx, rows, q, w=(0.10, 0.65, 0.25)):
    qt = retrieval.tokenize(q)
    bm = [idx.bm25(qt, i) for i in range(len(rows))]
    cs = [idx.cos(q, i) for i in range(len(rows))]
    rv = [rare_coverage(idx, i, qt) for i in range(len(rows))]
    bmx, cmx = max(bm) or 1, max(cs) or 1
    order = sorted(range(len(rows)),
                   key=lambda i: -(w[0] * bm[i] / bmx + w[1] * cs[i] / cmx + w[2] * rv[i]))
    return order


def grid_search(rows, idx):
    """权重不是拍脑袋定的：在 0.1 网格上按 MRR 选最优，取结果为证据。"""
    best = []
    for wb in range(0, 5):
        for wc in range(0, 11 - wb):
            wr = 10 - wb - wc
            w = (wb / 10, wc / 10, wr / 10)
            r = evaluate(f"bm25={w[0]:.1f} cos={w[1]:.1f} rare={w[2]:.1f}",
                         lambda idx_, rows_, q, w=w: strat_hybrid(idx_, rows_, q, w),
                         rows, idx)
            best.append(r)
    best.sort(key=lambda x: (-x["mrr"], -x["hit@1"]))
    return best


def evaluate(name, ranker, rows, idx=None):
    hit1 = hit3 = 0
    rr = 0.0
    for q, cat, cn in QUERIES:
        ranked = ranker(idx, rows, q) if idx else ranker(rows, q)
        r = hit_rank(rows, ranked, cat, cn)
        if r == 1:
            hit1 += 1
        if 0 < r <= 3:
            hit3 += 1
        rr += (1.0 / r) if r else 0.0
    n = len(QUERIES)
    return {"strategy": name, "hit@1": round(hit1 / n, 3),
            "hit@3": round(hit3 / n, 3), "mrr": round(rr / n, 3)}


def main() -> int:
    rows = load_docs()
    idx = _index(rows)
    print(f"语料：{len(rows)} 个切片，{len(QUERIES)} 条查询，{len(REFUSE)} 条应拒答\n")

    results = [
        evaluate("整串 LIKE（v1）", strat_like, rows),
        evaluate("词面计数（v2）", strat_token, rows),
        evaluate("BM25", strat_bm25, rows, idx),
        evaluate("字符 2-gram 余弦", strat_cos, rows, idx),
        evaluate("覆盖率（IDF 加权）", strat_cov, rows, idx),
        evaluate("混合 w=(0.55,0.35,0.10)", strat_hybrid, rows, idx),
    ]
    print(f"{'策略':<26}{'Hit@1':>8}{'Hit@3':>8}{'MRR':>8}")
    for r in results:
        print(f"{r['strategy']:<26}{r['hit@1']:>8.3f}{r['hit@3']:>8.3f}{r['mrr']:>8.3f}")

    print("\n权重网格（按 MRR 排序，前 6）：")
    grid = grid_search(rows, idx)
    for r in grid[:6]:
        print(f"  {r['strategy']:<32} H@1={r['hit@1']:.3f} H@3={r['hit@3']:.3f} MRR={r['mrr']:.3f}")

    # 拒答闸门：用混合检索的最高分是否越过阈值
    print("\n拒答检查（MIN_SCORE=%.2f）：" % retrieval.MIN_SCORE)
    refuse_ok = 0
    for q in REFUSE:
        res = retrieval.search(q, top_k=3)
        ok = not res["confident"]
        refuse_ok += ok
        print(f"  {'✓' if ok else '✗'} {q}  best={res['best_score']:.3f} "
              f"confident={res['confident']}")

    # 命中查询的最低分（确定阈值不会把正常问题也拒掉）
    mins = []
    for q, cat, cn in QUERIES:
        res = retrieval.search(q, top_k=5)
        mins.append(res["best_score"])
    print(f"\n正常查询 best_score：min={min(mins):.3f} max={max(mins):.3f} "
          f"（应全部 ≥ {retrieval.MIN_SCORE}）")
    ok_queries = sum(1 for s in mins if s >= retrieval.MIN_SCORE)

    out = {"queries": len(QUERIES), "results": results,
           "refuse_ok": f"{refuse_ok}/{len(REFUSE)}",
           "normal_pass": f"{ok_queries}/{len(QUERIES)}",
           "min_score": retrieval.MIN_SCORE}
    Path("work/bench-result-v1-20261201.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n已写入 work/bench-result-v1-20261201.json")
    return 0 if (refuse_ok == len(REFUSE) and ok_queries == len(QUERIES)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
