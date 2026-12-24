"""W3 权重定型：在候选权重里选 MRR 最优，并打印未命中样本，便于判断是检索问题还是标注问题。"""
import importlib.util
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location("bench", root / "work" / "bench-retrieval-v1-20261201.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)

rows = b.load_docs()
idx = b._index(rows)

CANDIDATES = [
    (0.65, 0.35, 0.00), (0.50, 0.50, 0.00), (0.35, 0.65, 0.00),
    (0.20, 0.80, 0.00), (0.00, 0.85, 0.15), (0.00, 0.70, 0.30),
    (0.20, 0.50, 0.30), (0.30, 0.40, 0.30), (0.10, 0.45, 0.45),
]

print(f"{'w(bm25,cos,cov)':<22}{'H@1':>7}{'H@3':>7}{'MRR':>7}")
best = None
for w in CANDIDATES:
    r = b.evaluate(str(w), lambda i, ro, q, w=w: b.strat_hybrid(i, ro, q, w), rows, idx)
    print(f"{str(w):<22}{r['hit@1']:>7.3f}{r['hit@3']:>7.3f}{r['mrr']:>7.3f}")
    if best is None or r["mrr"] > best[1]["mrr"]:
        best = (w, r)

w = best[0]
print(f"\n选定权重 w={w}，MRR={best[1]['mrr']:.3f}")
print("未在第一位命中的查询：")
for q, cat, cns in b.QUERIES:
    order = b.strat_hybrid(idx, rows, q, w)
    rank = b.hit_rank(rows, order, cat, cns)
    if rank != 1:
        top = rows[order[0]]
        print(f"  #{rank} {q}")
        print(f"      gold={cat}#{sorted(cns)} top1={top['title'][:5]}#{top['chunk_no']}  "
              f"{top['content'][:50]}")
