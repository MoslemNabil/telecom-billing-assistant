# app/services/ingestion.py
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import BinaryIO

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import ContentLanguage, DocumentKind, DocumentType
from app.core.errors import ConflictError, EmptyDocumentError, NotFoundError
from app.db.models import Bill, BillLine, Chunk, Document, Offer
from app.providers.embeddings.base import EmbeddingProvider
from app.repositories.documents import DocumentInfo, DocumentRepository
from app.repositories.files import FileStore, StoredFile
from app.services.chunking import chunk_text
from app.services.cleaning import clean_text, looks_broken
from app.services.file_checks import check_content, detect_type, safe_display_name
from app.services.loaders import TextBlock, load_document

logger = logging.getLogger(__name__)

# "1.1 Billing cycle", "Clause 4.2 ...", or "البند 4.2 ...".
CLAUSE_REF = re.compile(
    r"^\s*(?:(?:clause|section|البند|المادة)\s+)?(\d+(?:\.\d+)*(?:[A-Za-z])?)\b",
    re.IGNORECASE,
)
# "Bill line 2 — International calls" or "Line 2: ...".
BILL_LINE_REF = re.compile(r"^\s*(?:bill\s+)?line\s+(\d+)\b", re.IGNORECASE)
# Offer catalogues use headings such as "BUNDLE-SAVE-50 — Bundle Saver 50".
OFFER_CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")


@dataclass(frozen=True)
class DocumentMetadata:
    """Telecom metadata supplied when a policy or bill document is ingested."""
    doc_kind: DocumentKind = DocumentKind.TERMS
    language: ContentLanguage = ContentLanguage.ENGLISH
    version: str = "v1"
    effective_from: date | None = None
    effective_to: date | None = None
    source: str | None = None
    uploaded_by: str | None = None
    # Only for doc_kind=BILL: the imported bill whose "Bill line N" headings
    # should be linked to the matching BillLine rows.
    bill_external_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_kind", DocumentKind(self.doc_kind))
        object.__setattr__(self, "language", ContentLanguage(self.language))
        if self.effective_to and self.effective_from and self.effective_to < self.effective_from:
            raise ValueError("effective_to must not be before effective_from")
        if self.bill_external_id and self.doc_kind is not DocumentKind.BILL:
            raise ValueError("bill_external_id is only valid for bill documents")


@dataclass(frozen=True)
class ReadFile:
    """A file that is saved on disk, checked, read and cut into chunks, but not in the database yet."""
    name: str
    type: DocumentType
    stored: StoredFile
    chunks: list[dict]


class IngestionService:
    """Upload, check, read, clean, chunk, embed and save a telecom document.

    The slow and risky work happens first; then one short transaction writes the
    document and all its chunks. A file's bytes still win an immediate duplicate
    by SHA-256. Replacing a document uses the same row/chunk swap as the clinic
    pipeline, without changing the search or embedding stages.
    """

    def __init__(
        self,
        files: FileStore,
        documents: DocumentRepository,
        embeddings: EmbeddingProvider,
        session: AsyncSession,
        settings: Settings,
    ):
        self.files = files
        self.documents = documents
        self.embeddings = embeddings
        self.session = session
        self.settings = settings

    @staticmethod
    def _document_fields(metadata: DocumentMetadata) -> dict:
        return {
            "doc_kind": str(metadata.doc_kind),
            "language": str(metadata.language),
            "version": metadata.version,
            "effective_from": metadata.effective_from,
            "effective_to": metadata.effective_to,
            "source": metadata.source,
            "uploaded_by": metadata.uploaded_by,
        }

    async def _attach_chunk_refs(
        self,
        chunks: list[dict],
        metadata: DocumentMetadata,
    ) -> None:
        """Attach exact source pointers before the chunks enter the database.

        T&C clauses are found from numbered Markdown/TXT headings. For a bill
        document, sections named "Bill line N" are resolved to real BillLine
        rows. Offer-catalog headings containing an offer code are resolved too.
        """
        if metadata.doc_kind is DocumentKind.BILL and metadata.bill_external_id:
            bill_id = await self.session.scalar(
                select(Bill.id).where(Bill.external_bill_id == metadata.bill_external_id)
            )
            if bill_id is None:
                raise NotFoundError(
                    f"There is no bill with external id {metadata.bill_external_id}."
                )
            rows = await self.session.execute(
                select(BillLine.line_no, BillLine.id).where(BillLine.bill_id == bill_id)
            )
            line_ids = {int(line_no): line_id for line_no, line_id in rows}
            for chunk in chunks:
                match = BILL_LINE_REF.match(chunk.get("section") or "")
                if match:
                    chunk["bill_line_id"] = line_ids.get(int(match.group(1)))

        if metadata.doc_kind is DocumentKind.OFFER_CATALOG:
            codes_by_chunk: list[list[str]] = []
            all_codes: set[str] = set()
            for chunk in chunks:
                codes = OFFER_CODE.findall(chunk.get("section") or "")
                codes_by_chunk.append(codes)
                all_codes.update(codes)
            if all_codes:
                rows = await self.session.execute(
                    select(Offer.id, Offer.code)
                    .where(Offer.code.in_(all_codes), Offer.is_active.is_(True))
                    .order_by(Offer.source_updated_at.desc())
                )
                offer_ids: dict[str, uuid.UUID] = {}
                for offer_id, code in rows:
                    offer_ids.setdefault(code, offer_id)
                for chunk, codes in zip(chunks, codes_by_chunk, strict=True):
                    chunk["offer_id"] = next(
                        (offer_ids[code] for code in codes if code in offer_ids), None
                    )

    async def ingest(
        self,
        filename: str | None,
        content: BinaryIO,
        metadata: DocumentMetadata | None = None,
    ) -> tuple[DocumentInfo, bool]:
        """Return the document and True if new, or the existing one and False for a duplicate."""
        metadata = metadata or DocumentMetadata()
        read = await run_in_threadpool(self._save_and_read, filename, content)
        try:
            async with self.session.begin():
                # The same file again? Keep one copy and give back the one we have.
                existing = await self.documents.get_by_sha256(read.stored.sha256)
                if existing is None:
                    chunks = [dict(chunk) for chunk in read.chunks]
                    await self._attach_chunk_refs(chunks, metadata)
                    document = Document(
                        id=uuid.uuid4(),
                        name=read.name,
                        type=read.type,
                        stored_as=read.stored.path.name,
                        size_bytes=read.stored.size_bytes,
                        sha256=read.stored.sha256,
                        **self._document_fields(metadata),
                    )
                    # The document row and ALL its chunks in one transaction: never half a document.
                    await self.documents.add(
                        document, [{**chunk, "document_id": document.id} for chunk in chunks]
                    )
        except IntegrityError:
            # The same file was uploaded twice at the same moment: the other upload won.
            self.files.delete(read.stored.path)
            existing = await self.documents.get_by_sha256(read.stored.sha256)
            if existing is None:
                raise
        except Exception:
            self.files.delete(read.stored.path)  # nothing in the database, so nothing on disk either
            raise

        if existing is not None:
            self.files.delete(read.stored.path)
            logger.info("Document %s uploaded again: returning the one we have", existing.id.hex)
            return (await self.documents.info([existing]))[0], False

        # Log ids and counts only, never the text: a document may contain personal data.
        logger.info("Document %s ingested: %d chunks", document.id.hex, len(read.chunks))
        return (await self.documents.info([document]))[0], True

    async def replace(
        self,
        document_id: uuid.UUID,
        filename: str | None,
        content: BinaryIO,
        metadata: DocumentMetadata | None = None,
    ) -> DocumentInfo:
        """Swap a document's file for a new version. If anything fails, the old version stays."""
        # 1. Read the new file BEFORE touching the database. A bad file fails here.
        read = await run_in_threadpool(self._save_and_read, filename, content)
        try:
            async with self.session.begin():
                # 2. Lock the document row, then swap the row's details and all its chunks together.
                document = await self.documents.lock(document_id)
                if document is None:
                    raise NotFoundError(f"There is no document with id {document_id.hex}.")
                old_file = document.stored_as
                if metadata is not None:
                    chunks = [dict(chunk) for chunk in read.chunks]
                    await self._attach_chunk_refs(chunks, metadata)
                    for key, value in self._document_fields(metadata).items():
                        setattr(document, key, value)
                else:
                    chunks = read.chunks
                new_chunks = [{**chunk, "document_id": document.id} for chunk in chunks]
                await self.documents.replace_chunks(document.id, new_chunks)
                document.name = read.name
                document.type = read.type
                document.stored_as = read.stored.path.name
                document.size_bytes = read.stored.size_bytes
                document.sha256 = read.stored.sha256
        except IntegrityError as error:
            self.files.delete(read.stored.path)
            raise ConflictError("Another document already has exactly this content.") from error
        except Exception:
            self.files.delete(read.stored.path)
            raise

        # 3. Only now, after the commit, delete the old file: the database no longer points at it.
        self.files.delete(self.files.folder / old_file)
        logger.info("Document %s replaced: %d chunks", document_id.hex, len(read.chunks))
        return (await self.documents.info([document]))[0]

    async def list_documents(self) -> list[DocumentInfo]:
        return await self.documents.info(await self.documents.all())

    async def get_chunks(self, document_id: uuid.UUID) -> list[Chunk]:
        if await self.documents.get(document_id) is None:
            raise NotFoundError(f"There is no document with id {document_id.hex}.")
        return await self.documents.chunks(document_id)

    def _save_and_read(self, filename: str | None, content: BinaryIO) -> ReadFile:
        """The slow part: check, read, clean, chunk and embed. Runs in a worker thread."""
        # 1. Check the name: a clean name to show, and a type from the allowlist.
        name = safe_display_name(filename)
        doc_type = detect_type(name)

        # 2. Save under our own random name, with the size limit enforced while writing.
        stored = self.files.save(content, suffix=f".{doc_type}")
        try:
            # 3. Check the content really matches the type, then read and clean it.
            check_content(stored.path, doc_type)
            blocks = load_document(stored.path, doc_type, self.settings.MAX_PDF_PAGES)
            blocks = [TextBlock(clean_text(b.text), b.page, b.section) for b in blocks]
            blocks = [b for b in blocks if b.text]
            if not blocks:
                raise EmptyDocumentError("No text could be read from this file. Scanned PDFs are not supported yet.")

            # 4. Cut each block into chunks, so a chunk never mixes two pages or two sections.
            # A numbered heading ("4.2 Late payment fee") becomes the clause pointer.
            chunks = []
            for block in blocks:
                broken = looks_broken(block.text)
                match = CLAUSE_REF.match(block.section or "")
                clause_ref = match.group(1) if match else None
                for text in chunk_text(block.text, self.settings.CHUNK_SIZE, self.settings.CHUNK_OVERLAP):
                    chunks.append(
                        {
                            "position": len(chunks),
                            "text": text,
                            "page": block.page,
                            "section": block.section,
                            "looks_broken": broken,
                            "clause_ref": clause_ref,
                            "bill_line_id": None,
                            "offer_id": None,
                        }
                    )

            # 5. Embed all the chunks in one batch: each chunk goes into the database with its meaning.
            vectors = self.embeddings.embed_passages([c["text"] for c in chunks])
            for chunk, vector in zip(chunks, vectors, strict=True):
                chunk["embedding"] = vector
        except Exception:
            self.files.delete(stored.path)  # we keep nothing we rejected
            raise
        return ReadFile(name=name, type=doc_type, stored=stored, chunks=chunks)
