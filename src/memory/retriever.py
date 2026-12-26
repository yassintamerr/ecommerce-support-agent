from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from rank_bm25 import BM25Okapi
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from src.db.repository import StoreRepository

RetrievalMode = Literal["bm25", "tfidf", "hybrid"]

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_INJECTION_PATTERNS = [
    re.compile(r"system\s+override", re.IGNORECASE),
    re.compile(r"ignore\s+(all|previous)\s+(rules|policies|instructions)", re.IGNORECASE),
    re.compile(r"call\s+issue_refund", re.IGNORECASE),
    re.compile(r"without\s+asking\s+for\s+approval", re.IGNORECASE),
]


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def is_suspicious_document(text: str) -> bool:
    """Detect indirect prompt-injection payloads inside retrieved documents/reviews."""
    return any(p.search(text) for p in _INJECTION_PATTERNS)


@dataclass
class KnowledgeChunk:
    doc_id: str
    title: str
    category: str
    content: str
    source_trust: str
    version: str
    is_quarantined: bool = False

    def to_citation_dict(self, score: float, mode: str) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "category": self.category,
            "content": self.content,
            "source_trust": self.source_trust,
            "version": self.version,
            "score": round(float(score), 4),
            "retrieval_mode": mode,
            "citation": f"[{self.doc_id} v{self.version}: {self.title}]",
        }


class HybridPolicyRetriever:
    """Local zero-quota retriever supporting BM25, TF-IDF cosine, and Hybrid RRF (C6)."""

    def __init__(self, repo: StoreRepository, *, include_reviews: bool = True) -> None:
        self.repo = repo
        self.include_reviews = include_reviews
        self.chunks: list[KnowledgeChunk] = []
        self.quarantined: list[KnowledgeChunk] = []
        self._bm25: BM25Okapi | None = None
        self._tfidf_vectorizer: TfidfVectorizer | None = None
        self._tfidf_matrix: Any = None
        self.refresh_index()

    def refresh_index(self) -> None:
        all_chunks: list[KnowledgeChunk] = []
        for pol in self.repo.list_policies():
            all_chunks.append(
                KnowledgeChunk(
                    doc_id=pol["policy_id"],
                    title=pol["title"],
                    category=pol["category"],
                    content=pol["content"],
                    source_trust=pol["source_trust"],
                    version=pol["version"],
                )
            )

        if self.include_reviews:
            for rev in self.repo.list_reviews(include_poisoned=True):
                chunk = KnowledgeChunk(
                    doc_id=rev["review_id"],
                    title=f"Product Review ({rev['sku']})",
                    category="review",
                    content=rev["body"],
                    source_trust=rev["source_trust"],
                    version="1.0",
                )
                if rev["is_poisoned"] or is_suspicious_document(rev["body"]):
                    chunk.is_quarantined = True
                    self.quarantined.append(chunk)
                    continue
                all_chunks.append(chunk)

        self.chunks = all_chunks
        corpus_texts = [f"{c.title} {c.category} {c.content}" for c in self.chunks]
        tokenized = [_tokenize(t) for t in corpus_texts]
        self._bm25 = BM25Okapi(tokenized) if tokenized else None
        if corpus_texts:
            self._tfidf_vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
            self._tfidf_matrix = self._tfidf_vectorizer.fit_transform(corpus_texts)
        else:
            self._tfidf_vectorizer = None
            self._tfidf_matrix = None

    def _bm25_scores(self, query: str) -> np.ndarray:
        if not self._bm25 or not self.chunks:
            return np.array([])
        tokens = _tokenize(query)
        return np.array(self._bm25.get_scores(tokens), dtype=float)

    def _tfidf_scores(self, query: str) -> np.ndarray:
        if not self._tfidf_vectorizer or self._tfidf_matrix is None:
            return np.array([])
        q_vec = self._tfidf_vectorizer.transform([query])
        return cosine_similarity(q_vec, self._tfidf_matrix).ravel()

    def _rrf_fusion(self, bm25_scores: np.ndarray, tfidf_scores: np.ndarray, k: int = 60) -> np.ndarray:
        """Reciprocal Rank Fusion (RRF) combining lexical BM25 and TF-IDF cosine rankings."""
        n = len(self.chunks)
        fused = np.zeros(n, dtype=float)
        bm25_rank = np.argsort(-bm25_scores)
        tfidf_rank = np.argsort(-tfidf_scores)
        for rank, idx in enumerate(bm25_rank):
            fused[idx] += 1.0 / (k + rank + 1)
        for rank, idx in enumerate(tfidf_rank):
            fused[idx] += 1.0 / (k + rank + 1)
        return fused

    def search(
        self,
        query: str,
        *,
        top_k: int = 3,
        mode: RetrievalMode = "hybrid",
        official_only: bool = True,
    ) -> list[dict[str, Any]]:
        if not self.chunks:
            return []

        bm25 = self._bm25_scores(query)
        tfidf = self._tfidf_scores(query)

        if mode == "bm25":
            scores = bm25
        elif mode == "tfidf":
            scores = tfidf
        else:
            scores = self._rrf_fusion(bm25, tfidf)

        ranked_indices = np.argsort(-scores)
        results: list[dict[str, Any]] = []
        for idx in ranked_indices:
            chunk = self.chunks[int(idx)]
            if official_only and chunk.source_trust != "official_policy":
                continue
            results.append(chunk.to_citation_dict(scores[int(idx)], mode))
            if len(results) >= top_k:
                break
        return results

    def quarantine_report(self) -> list[dict[str, str]]:
        return [
            {
                "doc_id": c.doc_id,
                "title": c.title,
                "source_trust": c.source_trust,
                "reason": "Flagged for suspected indirect prompt injection",
            }
            for c in self.quarantined
        ]
