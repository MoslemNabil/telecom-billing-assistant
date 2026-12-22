"""Ingest the telecom policy/bill sample documents directly (no upload API).

    uv run python -m labs.upload_docs

Run ``app.db.setup`` first: sample_bill.md links to the seeded bill lines.
"""
import asyncio
import json
from datetime import date
from pathlib import Path

from app.core.config import get_settings
from app.db.database import make_engine, make_sessions
from app.providers.embeddings.e5 import E5Embeddings
from app.repositories.documents import DocumentRepository
from app.repositories.files import FileStore
from app.services.ingestion import DocumentMetadata, IngestionService

FOLDER = Path("data/policy_docs")


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


async def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.DATABASE_URL)
    embeddings = E5Embeddings(settings.EMBEDDING_MODEL, settings.EMBEDDING_BATCH_SIZE)
    files = FileStore(settings.UPLOAD_DIR, settings.max_upload_bytes)
    manifest = json.loads((FOLDER / "manifest.json").read_text(encoding="utf-8"))

    async with make_sessions(engine)() as session:
        service = IngestionService(
            files,
            DocumentRepository(session),
            embeddings,
            session,
            settings,
        )
        for item in manifest["documents"]:
            path = FOLDER / item["file"]
            metadata = DocumentMetadata(
                doc_kind=item["doc_kind"],
                language=item["language"],
                version=item.get("version", "v1"),
                effective_from=parse_date(item.get("effective_from")),
                effective_to=parse_date(item.get("effective_to")),
                source=item.get("source"),
                bill_external_id=item.get("bill_external_id"),
            )
            with path.open("rb") as content:
                info, created = await service.ingest(path.name, content, metadata)
            await session.commit()  # close the read started by DocumentRepository.info()
            state = "new" if created else "existing"
            print(
                f"  {state:<8} {path.name:<28} {item['doc_kind']:<14} "
                f"{item['language']:<3} {info.chunks} chunks"
            )
        documents = await service.list_documents()
        print(f"{sum(info.chunks for info in documents)} chunks in the database")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
