# app/db/models.py
"""The telecom billing assistant's tables, written as SQLAlchemy classes."""
import uuid
from datetime import date, datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# The embedding model's vector size. It must match the model in settings: the app checks at startup.
EMBEDDING_DIM = 384
# Words for keyword search, from English and Arabic: each language drops its own stop words and stems its own words.
WORDS = "to_tsvector('english', text) || to_tsvector('arabic', text)"


class Base(DeclarativeBase):
    """Every table class inherits from Base, so SQLAlchemy knows all of them."""


# ===== Policy knowledge: uploaded documents and their chunks =====

class Document(Base):
    """A versioned policy, terms, offer-terms or help document."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("type IN ('pdf', 'txt', 'md')", name="document_type"),
        CheckConstraint(
            "doc_kind IN ('bill', 'terms', 'offer_catalog', 'billing_faq', 'privacy', "
            "'complaint_policy', 'internal_guidance')",
            name="document_kind",
        ),
        CheckConstraint("language IN ('ar', 'en', 'bilingual')", name="document_language"),
        CheckConstraint(
            "effective_from IS NULL OR effective_to IS NULL OR effective_to >= effective_from",
            name="document_effective_window",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    type: Mapped[str]
    stored_as: Mapped[str]  # our random file name on disk
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(unique=True)  # the same file content is stored once
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    doc_kind: Mapped[str] = mapped_column(default="terms")
    language: Mapped[str] = mapped_column(default="en")
    version: Mapped[str] = mapped_column(default="v1")
    effective_from: Mapped[date | None]
    effective_to: Mapped[date | None]
    source: Mapped[str | None]
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    is_current: Mapped[bool] = mapped_column(default=True)
    uploaded_by: Mapped[str | None]


class Chunk(Base):
    """One searchable piece of an uploaded document, kept close to the original clinic model."""

    __tablename__ = "chunks"
    __table_args__ = (
        # HNSW: a graph index that finds the nearest vectors without comparing against every row.
        Index("chunks_embedding_hnsw", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
        # GIN: an inverted index, word -> the chunks that contain it.
        Index("chunks_words_gin", "words", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)  # the database numbers them: 1, 2, 3 ...
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int]  # 0, 1, 2 ... inside its document
    text: Mapped[str]
    page: Mapped[int | None]
    section: Mapped[str | None]
    # Exact source pointers for a citation. A policy clause uses clause_ref; a
    # bill-derived chunk uses bill_line_id; an offer excerpt may use offer_id.
    clause_ref: Mapped[str | None]
    bill_line_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bill_lines.id", ondelete="SET NULL")
    )
    offer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("offers.id", ondelete="SET NULL")
    )
    looks_broken: Mapped[bool] = mapped_column(default=False)  # broken Arabic from a bad PDF
    # Its meaning, as 384 numbers. Deferred: not loaded unless we ask for it.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM), deferred=True)
    # Its words, for keyword search. PostgreSQL computes it from `text` on every insert or update.
    words: Mapped[str] = mapped_column(TSVECTOR, Computed(WORDS, persisted=True), deferred=True)

    document: Mapped[Document] = relationship()
    bill_line: Mapped["BillLine | None"] = relationship()
    offer: Mapped["Offer | None"] = relationship()


# ===== Billing-domain read models =====

class Customer(Base):
    """The account holder whose bills and callbacks the assistant may discuss."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("preferred_language IN ('ar', 'en')", name="customer_language"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(unique=True)
    full_name: Mapped[str]
    full_name_ar: Mapped[str | None]
    preferred_language: Mapped[str] = mapped_column(default="en")
    phone_e164: Mapped[str] = mapped_column(index=True)
    email: Mapped[str | None]
    plan_code: Mapped[str]
    segment: Mapped[str]
    region: Mapped[str]
    tenure_start: Mapped[date | None]
    is_active: Mapped[bool] = mapped_column(default=True)
    source_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Offer(Base):
    """A versioned offer with structured terms and eligibility rules."""

    __tablename__ = "offers"
    __table_args__ = (
        UniqueConstraint("code", "version", name="offer_code_version"),
        CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name="offer_valid_window",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str]
    version: Mapped[str] = mapped_column(default="v1")
    title_en: Mapped[str]
    title_ar: Mapped[str]
    description_en: Mapped[str] = mapped_column(Text)
    description_ar: Mapped[str] = mapped_column(Text)
    valid_from: Mapped[date]
    valid_to: Mapped[date | None]
    is_active: Mapped[bool] = mapped_column(default=True)
    discount_terms: Mapped[dict] = mapped_column(JSONB, default=dict)
    eligibility_rules: Mapped[dict] = mapped_column(JSONB, default=dict)
    terms_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    terms_document: Mapped[Document | None] = relationship()


class Ticket(Base):
    """An imported, read-only customer-service ticket."""

    __tablename__ = "tickets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    external_ticket_id: Mapped[str] = mapped_column(unique=True)
    category: Mapped[str]
    subject: Mapped[str]
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str]
    priority: Mapped[str]
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    customer: Mapped[Customer] = relationship()


class Bill(Base):
    """One customer bill and its totals. It is read-only application data."""

    __tablename__ = "bills"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'issued', 'paid', 'overdue', 'void')",
            name="bill_status",
        ),
        CheckConstraint("subtotal >= 0", name="bill_subtotal_nonnegative"),
        CheckConstraint("discount_total >= 0", name="bill_discount_nonnegative"),
        CheckConstraint("tax_total >= 0", name="bill_tax_nonnegative"),
        CheckConstraint("total_due >= 0", name="bill_total_nonnegative"),
        CheckConstraint("amount_paid >= 0", name="bill_paid_nonnegative"),
        CheckConstraint("balance_due >= 0", name="bill_balance_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    external_bill_id: Mapped[str] = mapped_column(unique=True)
    period_start: Mapped[date]
    period_end: Mapped[date]
    issued_on: Mapped[date]
    due_on: Mapped[date]
    currency: Mapped[str] = mapped_column(String(3))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    discount_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_due: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    balance_due: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    status: Mapped[str] = mapped_column(default="issued")
    source_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    customer: Mapped[Customer] = relationship()
    lines: Mapped[list["BillLine"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan", passive_deletes=True
    )


class BillLine(Base):
    """A single charge, discount, or tax line on a bill."""

    __tablename__ = "bill_lines"
    __table_args__ = (
        UniqueConstraint("bill_id", "line_no", name="bill_line_number"),
        CheckConstraint(
            "kind IN ('subscription', 'usage', 'one_time', 'discount', 'tax', 'adjustment')",
            name="bill_line_kind",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bill_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bills.id", ondelete="CASCADE"))
    line_no: Mapped[int]
    kind: Mapped[str]
    description_en: Mapped[str] = mapped_column(Text)
    description_ar: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    unit: Mapped[str | None]
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"))
    offer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("offers.id", ondelete="SET NULL")
    )
    details: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

    bill: Mapped[Bill] = relationship(back_populates="lines")
    offer: Mapped[Offer | None] = relationship()


# ===== Human-agent scheduling and callbacks =====

class AgentSlot(Base):
    """A time a named human agent can take a callback."""

    __tablename__ = "agent_slots"
    __table_args__ = (
        UniqueConstraint("agent_ref", "starts_at", name="agent_slot_start"),
        CheckConstraint("ends_at > starts_at", name="agent_slot_time_window"),
        Index("agent_slots_starts_at_idx", "starts_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    agent_ref: Mapped[str]
    agent_name: Mapped[str]
    languages: Mapped[list[str]] = mapped_column(JSONB, default=list)
    skills: Mapped[list[str]] = mapped_column(JSONB, default=list)
    timezone: Mapped[str] = mapped_column(default="UTC")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivery_channel: Mapped[str] = mapped_column(default="phone")


class Callback(Base):
    """A callback booking. Booked rows reserve a slot through a partial unique index."""

    __tablename__ = "callbacks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('booked', 'cancelled', 'completed', 'no_show')",
            name="callback_status",
        ),
        CheckConstraint("language IN ('ar', 'en')", name="callback_language"),
        # At most ONE booked callback per agent slot. Cancelled ones don't count.
        Index("one_callback_per_slot", "agent_slot_id", unique=True,
              sqlite_where=text("status = 'booked'"), postgresql_where=text("status = 'booked'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(unique=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_slot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_slots.id"))
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL")
    )
    language: Mapped[str]
    reason_code: Mapped[str | None]
    reason_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(default="booked")
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)
    cancellation_idempotency_key: Mapped[str | None] = mapped_column(unique=True)
    identity_verification_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    customer: Mapped[Customer] = relationship()
    agent_slot: Mapped[AgentSlot] = relationship()
    ticket: Mapped[Ticket | None] = relationship()


# ===== Chat memory =====

class Chat(Base):
    """A customer chat, close to the clinic Conversation model plus ownership and language."""

    __tablename__ = "chats"
    __table_args__ = (
        CheckConstraint("language IN ('ar', 'en')", name="chat_language"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    language: Mapped[str] = mapped_column(default="en")
    # A callback waiting to confirm: id, tool, arguments, confirm, details, expiry.
    pending_action: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    customer: Mapped[Customer] = relationship()


class ChatMessage(Base):
    """One message stored as the model saw it, plus its verified citation record."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'tool')", name="message_role"),
        CheckConstraint(
            "grounding_status IS NULL OR grounding_status IN ('verified', 'refused', 'tool_only')",
            name="message_grounding_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)  # also the order in the chat
    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    role: Mapped[str]
    content: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    tool_call_id: Mapped[str | None]
    citations: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    grounding_status: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
