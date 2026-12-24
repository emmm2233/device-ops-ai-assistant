"""临时调试：看未命中查询的 top1 究竟命中了哪条切片（判断是检索错还是标注错）。"""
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
for q, cat, cn in b.QUERIES:
    order = b.strat_hybrid(idx, rows, q)
    rank = b.hit_rank(rows, order, cat, cn)
    top = rows[order[0]]
    tag = "OK " if rank == 1 else f"#{rank}"
    print(f"{tag} {q}")
    print(f"      gold={cat}#{cn}  top1={top['title'][:5]}#{top['chunk_no']}  {top['content'][:52]}")
