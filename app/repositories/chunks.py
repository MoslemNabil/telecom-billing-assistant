# app/repositories/chunks.py
import re
from collections.abc import Iterable
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.db.models import BillLine, Chunk, Document

ARABIC_WORD = re.compile(r"[\u0600-\u06FF]+")
LATIN_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


def words_query(question: str):
    """The question's words as a full-text query that matches ANY of them (OR).

    Each language's words go to its own dictionary: English drops "what", "is", "the" and stems
    "tests" to "test"; Arabic stems "التحاليل" to "تحاليل". websearch_to_tsquery never fails on odd input.
    """
    english = " or ".join(LATIN_WORD.findall(question))
    arabic = " or ".join(ARABIC_WORD.findall(question))
    return func.websearch_to_tsquery("english", english).op("||")(func.websearch_to_tsquery("arabic", arabic))


def _scope_documents(query, doc_kinds: Iterable[str] | None = None):
    """Search only current, effective documents, optionally of particular kinds."""
    today = date.today()
    query = (
        query.join(Document, Chunk.document_id == Document.id)
        .where(
            Document.is_current.is_(True),
            or_(Document.effective_from.is_(None), Document.effective_from <= today),
            or_(Document.effective_to.is_(None), Document.effective_to >= today),
        )
    )
    if doc_kinds is not None:
        kinds = [str(kind) for kind in doc_kinds]
        if kinds:
            query = query.where(Document.doc_kind.in_(kinds))
    return query


class ChunkRepository:
    """Every search question about chunks. Each method returns (chunk id, score), best first."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def by_words(
        self,
        question: str,
        limit: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[tuple[int, float]]:
        """Keyword search: chunks that contain the question's words, ranked by PostgreSQL's ts_rank."""
        query = words_query(question)
        rank = func.ts_rank(Chunk.words, query)
        statement = select(Chunk.id, rank).where(Chunk.words.op("@@")(query))
        statement = _scope_documents(statement, doc_kinds)
        rows = await self.session.execute(
            statement.order_by(rank.desc()).limit(limit)
        )
        return [(chunk_id, float(score)) for chunk_id, score in rows]

    async def by_meaning(
        self,
        vector: list[float],
        limit: int,
        doc_kinds: Iterable[str] | None = None,
    ) -> list[tuple[int, float]]:
        """Vector search: the chunks whose embeddings are closest to the question's (cosine distance, via HNSW)."""
        distance = Chunk.embedding.cosine_distance(vector)
        statement = select(Chunk.id, distance).where(Chunk.embedding.is_not(None))
        statement = _scope_documents(statement, doc_kinds)
        rows = await self.session.execute(
            statement.order_by(distance).limit(limit)
        )
        return [(chunk_id, 1 - float(d)) for chunk_id, d in rows]  # similarity = 1 - distance

    async def get_many(self, ids: list[int]) -> dict[int, Chunk]:
        """The chunks themselves, with their document, for the ids search picked."""
        rows = await self.session.scalars(
            select(Chunk)
            .where(Chunk.id.in_(ids))
            .options(
                joinedload(Chunk.document),
                joinedload(Chunk.bill_line).joinedload(BillLine.bill),
                joinedload(Chunk.offer),
            )
        )
        return {chunk.id: chunk for chunk in rows}
