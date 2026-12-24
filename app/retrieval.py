"""混合检索（W3）：BM25 + 字符 2-gram TF-IDF 余弦，纯标准库实现。

为什么不用向量库：项目定位是「零第三方依赖、单文件可跑」。这里用字符 n-gram 的
TF-IDF 余弦替代语义向量——对「E-201」「液压油」这类强字面信号的任务够用，
但**它不懂同义词**（「空压机」查不到「压缩机」的段落），这是已知限制，写在 README 里。

评分：hybrid = W_BM25*bm25_norm + W_COS*cos_norm + W_COV*rare_cov（各自按候选集最大值归一）。
权重不是拍脑袋定的：work/bench-retrieval-v1-20261201.py 在 18 条人工标注查询上做网格搜索，
结论是 **BM25 权重收敛到 0**（词面精确率已被字符 2-gram 余弦覆盖，加 BM25 反而 H@1 从 0.833
掉到 0.778），于是保留实现、权重置 0，换语料时重跑网格即可。rare_cov 是「稀有词覆盖率」，
专门区分「润滑要求：配电柜无需润滑」这类只重复类名、不回答问题的切片。
低于 MIN_SCORE 视为无证据 → 上层拒答，而不是硬塞一条不相关的手册。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from . import db

_TOKEN_RE = re.compile(r"[A-Za-z]{1,4}-\d{2,4}|[A-Za-z]{2,}|\d{2,4}|[\u4e00-\u9fa5]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fa5]{2,}")

K1 = 1.5
B = 0.75
W_BM25 = 0.00             # 实测加权有害，详见 work/bench-retrieval-v1-20261201.py
W_COS = 0.70
W_COV = 0.30              # 稀有词覆盖率
# 无证据判据（28 条标定集上卡出来的，见 log/w3-retrieval-log）：
#   20 条真问题的 top1：score 0.743–1.000、coverage 0.16–1.00、rare_cov 0.14–1.00
#   8 条该拒答的问题：7 条全 0，剩下「员工体检安排在哪一天」score 0.730 / cov 0.065 / rare 0.10
# 三个阈值同时卡，取在两组之间的空档上（余量只有 0.02–0.04，样本再大要重标）。
MIN_SCORE = 0.700
MIN_COVERAGE = 0.120
MIN_RARE = 0.130


def tokenize(text: str) -> list[str]:
    """英文/编号整词 + 中文长串切 2 字滑窗（中文没分词器，按字级 n-gram 近似）。"""
    out: list[str] = []
    for m in _TOKEN_RE.findall(text):
        m = m.lower()
        out.append(m)
        if _CJK_RE.fullmatch(m) and len(m) > 2:
            out.extend(m[i:i + 2] for i in range(len(m) - 1))
    return out


def char_ngrams(text: str, n: int = 2) -> list[str]:
    s = re.sub(r"[\s\W_]+", "", text.lower())
    return [s[i:i + n] for i in range(max(0, len(s) - n + 1))]


@dataclass
class Doc:
    id: int
    title: str
    chunk_no: int
    content: str


class Index:
    """一次性把手册切片读进内存并建倒排；数据量小（150 条），重建成本可忽略。"""

    def __init__(self, docs: list[Doc]):
        self.docs = docs
        self.tokens = [tokenize(d.content) for d in docs]
        self.lens = [len(t) for t in self.tokens]
        self.avgdl = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        self.tf = [Counter(t) for t in self.tokens]
        self.df: Counter = Counter()
        for t in self.tokens:
            self.df.update(set(t))
        self.n = len(docs)
        self.tfvec = [self._tfidf_counter(Counter(char_ngrams(d.content))) for d in docs]
        self.norm = [math.sqrt(sum(v * v for v in vec.values())) or 1.0 for vec in self.tfvec]

    def _idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def _tfidf_counter(self, counts: Counter) -> dict[str, float]:
        return {g: (1 + math.log(c)) * self._idf(g) for g, c in counts.items() if c > 0}

    def bm25(self, qtokens: list[str], i: int) -> float:
        dl = self.lens[i] or 1
        score = 0.0
        for t in qtokens:
            f = self.tf[i].get(t, 0)
            if not f:
                continue
            score += self._idf(t) * (f * (K1 + 1)) / (f + K1 * (1 - B + B * dl / self.avgdl))
        return score

    def cos(self, qtext: str, i: int) -> float:
        q = self._tfidf_counter(Counter(char_ngrams(qtext)))
        if not q:
            return 0.0
        qn = math.sqrt(sum(v * v for v in q.values())) or 1.0
        dv = self.tfvec[i]
        return sum(v * dv.get(g, 0.0) for g, v in q.items()) / (qn * self.norm[i])

    def rare_terms(self, qtokens: list[str]) -> list[str]:
        """只在很少切片里出现的查询词：代码号、专有名词。"""
        thr = max(4, int(self.n * 0.03))
        return [t for t in qtokens if self.df.get(t, 0) <= thr]

    def rare_cov(self, i: int, rare: list[str]) -> float:
        """稀有词覆盖率。定位「条条都有类名、条条都不答题」的同文档干扰切片。"""
        if not rare:
            return 0.0
        toks = set(self.tokens[i])
        return sum(1 for t in rare if t in toks) / len(rare)

    def coverage(self, i: int, qtokens: list[str]) -> float:
        """IDF 加权的查询词覆盖率：判定「这条切片是否回答了这个问题」。

        只靠余弦会被单个高频词带偏——实测「员工体检安排在哪一天」靠「安排」两个字
        就能和「安排化学清洗」拿到 0.73 分。覆盖率是第二道判据：答非所问的切片
        通常只碰到查询里的一两个词。
        """
        if not qtokens:
            return 0.0
        toks = set(self.tokens[i])
        den = sum(self._idf(t) for t in set(qtokens))
        if not den:
            return 0.0
        return sum(self._idf(t) for t in set(qtokens) if t in toks) / den

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        qt = tokenize(query)
        rare = self.rare_terms(qt)
        bm = [self.bm25(qt, i) for i in range(self.n)]
        cs = [self.cos(query, i) for i in range(self.n)]
        cv = [self.rare_cov(i, rare) for i in range(self.n)]
        cov = [self.coverage(i, qt) for i in range(self.n)]
        bm_max, cs_max = max(bm, default=0) or 1.0, max(cs, default=0) or 1.0
        scored = []
        for i, d in enumerate(self.docs):
            s = (W_BM25 * (bm[i] / bm_max) + W_COS * (cs[i] / cs_max)
                 + W_COV * cv[i])
            if s > 0:
                scored.append((s, i, d))
        scored.sort(key=lambda x: -x[0])
        out = []
        for s, i, d in scored[:top_k]:
            out.append({
                "doc_id": d.id, "title": d.title, "chunk_no": d.chunk_no,
                "content": d.content, "score": round(s, 4),
                "bm25": round(bm[i], 3), "cos": round(cs[i], 3),
                "rare_cov": round(cv[i], 3), "coverage": round(cov[i], 3),
            })
        return out


_INDEX: Index | None = None
_SIG: tuple | None = None


def _load() -> Index:
    global _INDEX, _SIG
    conn = db.connect()
    rows = conn.execute(
        "SELECT c.id, d.title, c.chunk_no, c.content FROM manual_chunk c "
        "JOIN manual_doc d ON d.id = c.doc_id ORDER BY d.title DESC, c.chunk_no").fetchall()
    conn.close()
    # 同一本手册的 v1/v2/v3 只有首段不同，其余切片原文完全相同；
    # 不去重会把 top_k 全塞满同一段（实测 top3 是同一句的三份拷贝），
    # 这里按 (手册名去掉版本号, 切片号) 只留最新版本。
    seen: set[tuple[str, int]] = set()
    uniq = []
    for r in rows:
        base = re.sub(r"(（第 \d+ 版）|\s+v\d+)$", "", r["title"])
        key = (base, r["chunk_no"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    rows = uniq
    sig = (len(rows), rows[-1]["content"][:32] if rows else "")
    if _INDEX is None or _SIG != sig:
        _INDEX = Index([Doc(r["id"], r["title"], r["chunk_no"], r["content"]) for r in rows])
        _SIG = sig
    return _INDEX


def search(query: str, top_k: int = 3, min_score: float = MIN_SCORE) -> dict:
    """返回 {hits, best_score, confident}；confident=False 时上层应拒答。"""
    idx = _load()
    hits = idx.search(query, top_k=top_k)
    best = hits[0]["score"] if hits else 0.0
    cov = hits[0]["coverage"] if hits else 0.0
    rare_top = hits[0]["rare_cov"] if hits else 0.0
    hits = [h for h in hits
            if h["score"] >= min_score and h["coverage"] >= MIN_COVERAGE and h["rare_cov"] >= MIN_RARE]
    confident = bool(hits) and best >= min_score and cov >= MIN_COVERAGE and rare_top >= MIN_RARE
    return {"hits": hits, "best_score": best, "coverage": cov, "confident": confident}
