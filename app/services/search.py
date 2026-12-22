# app/services/search.py
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import inspect

from app.core.config import Settings
from app.db.models import Chunk
from app.providers.embeddings.base import EmbeddingProvider
from app.providers.rerankers.base import Reranker
from app.repositories.chunks import ChunkRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CitationLocator:
    """JSON-ready pointer from a retrieved chunk back to its exact source."""
    chunk_id: int
    source_kind: str  # bill_line, terms_clause, offer, or document
    document_id: str
    document_name: str
    doc_kind: str
    document_version: str
    language: str
    page: int | None
    section: str | None
    clause_ref: str | None
    bill_line_id: str | None
    bill_id: str | None
    bill_external_id: str | None
    bill_line_no: int | None
    offer_id: str | None
    offer_code: str | None
    effective_from: str | None
    effective_to: str | None


@dataclass(frozen=True)
class SearchHit:
    chunk: Chunk
    score: float  # the reranker's score: how well this chunk answers the question (0 to 1)

    @property
    def citation(self) -> CitationLocator:
        """The exact pointer the agent should attach to any claim using this hit."""
        chunk = self.chunk
        document = chunk.document

        bill_line = None
        bill = None
        if chunk.bill_line_id is not None and "bill_line" not in inspect(chunk).unloaded:
            bill_line = chunk.bill_line
            if bill_line is not None and "bill" not in inspect(bill_line).unloaded:
                bill = bill_line.bill

        offer = None
        if chunk.offer_id is not None and "offer" not in inspect(chunk).unloaded:
            offer = chunk.offer

        if chunk.bill_line_id is not None:
            source_kind = "bill_line"
        elif chunk.clause_ref and document.doc_kind == "terms":
            source_kind = "terms_clause"
        elif chunk.offer_id is not None:
            source_kind = "offer"
        else:
            source_kind = "document"

        return CitationLocator(
            chunk_id=chunk.id,
            source_kind=source_kind,
            document_id=str(document.id),
            document_name=document.name,
            doc_kind=document.doc_kind,
            document_version=document.version,
            language=document.language,
            page=chunk.page,
            section=chunk.section,
            clause_ref=chunk.clause_ref,
            bill_line_id=str(chunk.bill_line_id) if chunk.bill_line_id else None,
            bill_id=str(bill.id) if bill is not None else None,
            bill_external_id=bill.external_bill_id if bill is not None else None,
            bill_line_no=bill_line.line_no if bill_line is not None else None,
            offer_id=str(chunk.offer_id) if chunk.offer_id else None,
            offer_code=offer.code if offer is not None else None,
            effective_from=document.effective_from.isoformat() if document.effective_from else None,
            effective_to=document.effective_to.isoformat() if document.effective_to else None,
        )


@dataclass(frozen=True)
class SearchResult:
    hits: list[SearchHit]  # good enough to show, best first; empty means "nothing found"
    best_score: float | None  # the best score even if it was too low (useful for measuring)


def reciprocal_rank_fusion(*rankings: list[int], k: int) -> list[int]:
    """Merge ranked lists of chunk ids. Each list gives a chunk 1 / (k + its rank); the sums decide.

    Only the ranks count, never the raw scores, so lists with very different scores can be merged.
    """
    scores: dict[int, float] = defaultdict(float)
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] += 1 / (k + rank)
    return sorted(scores, key=scores.__getitem__, reverse=True)


class SearchService:
    """Find the chunks that answer a question: words + meaning, fused, then reranked and cut off."""

    def __init__(self, chunks: ChunkRepository, embeddings: EmbeddingProvider, reranker: Reranker, settings: Settings):
        self.chunks = chunks
        self.embeddings = embeddings
        self.reranker = reranker
        self.settings = settings

    async def by_words(
        self,
        question: str,
        limit: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[int]:
        return [
            chunk_id
            for chunk_id, _ in await self.chunks.by_words(question, limit, doc_kinds)
        ]

    async def by_meaning(
        self,
        question: str,
        limit: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[int]:
        # The model is slow Python work: run it in a worker thread.
        [vector] = await run_in_threadpool(self.embeddings.embed_queries, [question])
        return [
            chunk_id
            for chunk_id, _ in await self.chunks.by_meaning(vector, limit, doc_kinds)
        ]

    async def hybrid(
        self,
        question: str,
        limit: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[int]:
        kinds = None if doc_kinds is None else list(doc_kinds)
        words = await self.by_words(question, limit, kinds)
        meaning = await self.by_meaning(question, limit, kinds)
        return reciprocal_rank_fusion(words, meaning, k=self.settings.RRF_K)[:limit]

    async def reranked(
        self,
        question: str,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[SearchHit]:
        # 1. A wide net: the best candidates from both searches, fused.
        candidates = await self.hybrid(
            question, self.settings.SEARCH_CANDIDATES, doc_kinds
        )
        if not candidates:
            return []
        # 2. The reranker reads each candidate together with the question and scores it.
        chunks = await self.chunks.get_many(candidates)
        scores = await run_in_threadpool(
            self.reranker.score, question, [chunks[i].text for i in candidates]
        )
        hits = [SearchHit(chunks[i], s) for i, s in zip(candidates, scores, strict=True)]
        return sorted(hits, key=lambda hit: hit.score, reverse=True)

    async def search(
        self,
        question: str,
        top_k: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> SearchResult:
        ranked = await self.reranked(question, doc_kinds)
        if not ranked:
            return SearchResult(hits=[], best_score=None)
        # 3. Keep only what passes the measured threshold: better "nothing found" than a wrong chunk.
        hits = [hit for hit in ranked if hit.score >= self.settings.RERANK_THRESHOLD][:top_k]
        logger.info("Search: %d candidates, %d above the threshold, best score %.3f",
                    len(ranked), len(hits), ranked[0].score)
        return SearchResult(hits=hits, best_score=ranked[0].score)
