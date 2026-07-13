"""
Sparse/keyword retrieval (Master Prompt §6) - BM25 over tokenized chunks.

Pure-Python by default (matches §0.8's "don't add things speculatively"
spirit), with an optional compiled accelerator (§13 Phase 10) that never
changes behavior, only speed.

Phase 10 profiling note: at realistic RAG scale (5,000-20,000 docs, ~150
tokens/doc) the original `search()` rebuilt every document's term counts
from scratch and rescored *every* document in the corpus on *every* query,
regardless of whether the document shared any term with it - ~91ms/query,
almost entirely wasted work on documents that could never score above
zero. This version fixes that at the Python level first (§0.2 in spirit:
an optimization that changes results silently would be worse than the
slow version it replaced):

- `_Doc.term_counts` is computed once at upsert time, not rebuilt per query.
- `_postings` maps term -> {doc_id: term_count}, so `search()` only ever
  considers documents that share at least one query term - candidates are
  a hard subset of the corpus, not the whole corpus filtered after the fact.
- `_total_len` is maintained incrementally so `avg_doc_len` is O(1), not a
  full pass over every document.

The scoring formula itself is unchanged - this is a candidate-set and
caching optimization, not a ranking change; `test_phase10_hotpath.py`
`test_search_results_unchanged_by_the_optimization` pins that down.

On top of that, `jarvis.rag._hotpath_bridge` exposes an optional native
(`jarvis_hotpath.bm25_score`, compiled from `rust/hotpath`) scorer for the
one loop profiling showed was still CPU-bound in Python even after the
candidate-narrowing fix above: rescoring every *candidate* document against
every query term. It is never a hard dependency - see the bridge module's
own docstring for the fallback contract.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from jarvis.rag import _hotpath_bridge

logger = logging.getLogger("jarvis.rag.sparse_retriever")

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@dataclass
class _Doc:
    doc_id: str
    tokens: list[str]
    text: str
    source: str
    term_counts: dict[str, int] = field(default_factory=dict)


@dataclass
class BM25Index:
    k1: float = 1.5
    b: float = 0.75
    _docs: dict[str, _Doc] = field(default_factory=dict, repr=False)
    _df: dict[str, int] = field(default_factory=dict, repr=False)
    _postings: dict[str, dict[str, int]] = field(default_factory=dict, repr=False)
    _total_len: int = field(default=0, repr=False)

    def upsert(self, doc_id: str, text: str, source: str) -> None:
        if doc_id in self._docs:
            self.delete(doc_id)
        tokens = _tokenize(text)
        term_counts: dict[str, int] = {}
        for tok in tokens:
            term_counts[tok] = term_counts.get(tok, 0) + 1

        self._docs[doc_id] = _Doc(
            doc_id=doc_id, tokens=tokens, text=text, source=source, term_counts=term_counts
        )
        self._total_len += len(tokens)
        for term, count in term_counts.items():
            self._df[term] = self._df.get(term, 0) + 1
            self._postings.setdefault(term, {})[doc_id] = count

    def delete(self, doc_id: str) -> None:
        doc = self._docs.pop(doc_id, None)
        if doc is None:
            return
        self._total_len -= len(doc.tokens)
        for term in doc.term_counts:
            if term in self._df:
                self._df[term] -= 1
                if self._df[term] <= 0:
                    del self._df[term]
            posting = self._postings.get(term)
            if posting is not None:
                posting.pop(doc_id, None)
                if not posting:
                    del self._postings[term]

    def delete_by_source(self, source: str) -> int:
        ids = [doc_id for doc_id, doc in self._docs.items() if doc.source == source]
        for doc_id in ids:
            self.delete(doc_id)
        return len(ids)

    def _avg_doc_len(self) -> float:
        if not self._docs:
            return 0.0
        return self._total_len / len(self._docs)

    def _candidate_ids(self, query_terms: list[str]) -> set[str]:
        """Union of doc_ids that share at least one query term - the whole
        point of the postings index: never even look at a document that
        cannot possibly score above zero."""
        candidates: set[str] = set()
        for term in query_terms:
            candidates.update(self._postings.get(term, {}).keys())
        return candidates

    def search(self, query: str, top_k: int = 5) -> list[tuple[str, float]]:
        """Returns [(doc_id, bm25_score), ...] sorted descending. Never
        raises on a store with zero documents - just returns []."""
        if not self._docs:
            return []

        query_terms = _tokenize(query)
        if not query_terms:
            return []

        candidate_ids = self._candidate_ids(query_terms)
        if not candidate_ids:
            return []

        n_docs = len(self._docs)
        avg_len = self._avg_doc_len()

        native_candidates = [
            (doc_id, self._docs[doc_id].term_counts, len(self._docs[doc_id].tokens) or 1)
            for doc_id in candidate_ids
        ]

        if _hotpath_bridge.NATIVE_AVAILABLE:
            try:
                native_result = _hotpath_bridge.bm25_score_native(
                    query_terms=query_terms,
                    candidates=native_candidates,
                    df=dict(self._df),
                    n_docs=n_docs,
                    avg_len=avg_len,
                    k1=self.k1,
                    b=self.b,
                    top_k=top_k,
                )
            except Exception:
                # The native path is an optional accelerator, never a hard
                # dependency (§0.8) - a bug in it must degrade to the
                # already-tested pure-Python path below, loudly logged, not
                # a crash and not a silently wrong ranking (§0.2).
                logger.exception(
                    "native bm25 scorer raised - falling back to pure-Python scoring"
                )
                native_result = None
            if native_result is not None:
                return native_result

        return self._score_python(query_terms, candidate_ids, n_docs, avg_len, top_k)

    def _score_python(
        self,
        query_terms: list[str],
        candidate_ids: set[str],
        n_docs: int,
        avg_len: float,
        top_k: int,
    ) -> list[tuple[str, float]]:
        scores: dict[str, float] = {}

        for doc_id in candidate_ids:
            doc = self._docs[doc_id]
            score = 0.0
            doc_len = len(doc.tokens) or 1

            for term in query_terms:
                df = self._df.get(term, 0)
                if df == 0:
                    continue
                idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
                tf = doc.term_counts.get(term, 0)
                if tf == 0:
                    continue
                denom = tf + self.k1 * (1 - self.b + self.b * doc_len / (avg_len or 1))
                score += idf * (tf * (self.k1 + 1)) / denom

            if score > 0:
                scores[doc_id] = score

        ranked = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
        return ranked[:top_k]

    def get_text(self, doc_id: str) -> str | None:
        doc = self._docs.get(doc_id)
        return doc.text if doc else None

    def __len__(self) -> int:
        return len(self._docs)
