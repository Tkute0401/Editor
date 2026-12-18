"""Hybrid lexical (BM25) + dense/semantic retrieval with Reciprocal Rank Fusion (RRF)."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any


def _tokenize(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-zA-Z0-9]+", (text or "").lower()) if len(t) >= 2]


def _char_trigrams(text: str) -> Counter[str]:
    clean = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(clean) < 3:
        return Counter([clean]) if clean else Counter()
    return Counter(clean[i : i + 3] for i in range(len(clean) - 2))


def _cosine_trigram(q_tri: Counter[str], d_tri: Counter[str]) -> float:
    if not q_tri or not d_tri:
        return 0.0
    dot = sum(q_tri[k] * d_tri[k] for k in q_tri if k in d_tri)
    if dot <= 0:
        return 0.0
    nq = math.sqrt(sum(v * v for v in q_tri.values()))
    nd = math.sqrt(sum(v * v for v in d_tri.values()))
    return dot / (nq * nd) if nq > 0 and nd > 0 else 0.0


def bm25_rank(
    query: str,
    docs: list[dict[str, Any]],
    *,
    id_key: str = "id",
    text_key: str = "text",
    k1: float = 1.5,
    b: float = 0.75,
) -> list[tuple[str, float]]:
    """Rank documents using Okapi BM25 over tokenized text."""
    q_tokens = _tokenize(query)
    if not q_tokens or not docs:
        return [(str(d[id_key]), 0.0) for d in docs]

    doc_tokens = [_tokenize(str(d.get(text_key, ""))) for d in docs]
    n_docs = len(docs)
    avgdl = sum(len(t) for t in doc_tokens) / max(1, n_docs)

    df: Counter[str] = Counter()
    for toks in doc_tokens:
        for tok in set(toks):
            df[tok] += 1

    scored: list[tuple[str, float]] = []
    for doc, toks in zip(docs, doc_tokens, strict=False):
        tf = Counter(toks)
        dl = len(toks)
        score = 0.0
        for qt in q_tokens:
            if qt not in tf:
                continue
            n_q = df[qt]
            idf = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))
            f = tf[qt]
            denom = f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * ((f * (k1 + 1.0)) / max(1e-9, denom))
        scored.append((str(doc[id_key]), score))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def reciprocal_rank_fusion(
    ranked_lists: list[list[str]],
    *,
    k: int = 60,
) -> list[tuple[str, float]]:
    """Fuse multiple ranked ID lists using Reciprocal Rank Fusion (`sum(1 / (k + rank))`)."""
    fused: dict[str, float] = {}
    for rlist in ranked_lists:
        for rank, doc_id in enumerate(rlist):
            fused[doc_id] = fused.get(doc_id, 0.0) + (1.0 / (k + rank + 1))
    out = sorted(fused.items(), key=lambda x: x[1], reverse=True)
    return out


def hybrid_rank_candidates(
    query: str,
    docs: list[dict[str, Any]],
    *,
    id_key: str = "id",
    text_key: str = "text",
    dense_key: str = "dense_score",
    rrf_k: int = 60,
) -> list[dict[str, Any]]:
    """
    Hybrid retrieval combining BM25 lexical ranking and dense semantic ranking
    (using `dense_key` if provided, else trigram cosine fallback) via RRF.
    """
    if not docs:
        return []

    bm25_res = bm25_rank(query, docs, id_key=id_key, text_key=text_key)
    sparse_ids = [doc_id for doc_id, _ in bm25_res]
    bm25_map = dict(bm25_res)

    q_tri = _char_trigrams(query)
    dense_pairs: list[tuple[str, float]] = []
    for d in docs:
        did = str(d[id_key])
        if d.get(dense_key) is not None:
            d_score = float(d[dense_key])
        else:
            d_score = _cosine_trigram(q_tri, _char_trigrams(str(d.get(text_key, ""))))
        dense_pairs.append((did, d_score))
    dense_pairs.sort(key=lambda x: x[1], reverse=True)
    dense_ids = [doc_id for doc_id, _ in dense_pairs]
    dense_map = dict(dense_pairs)

    fused = reciprocal_rank_fusion([sparse_ids, dense_ids], k=rrf_k)
    max_rrf = 2.0 / (rrf_k + 1.0)
    results: list[dict[str, Any]] = []
    for did, rrf_raw in fused:
        results.append(
            {
                id_key: did,
                "rrf_score": round(rrf_raw / max(1e-9, max_rrf), 4),
                "bm25_score": round(bm25_map.get(did, 0.0), 4),
                "dense_score": round(dense_map.get(did, 0.0), 4),
            }
        )
    return results
