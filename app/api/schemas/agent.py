# app/api/schemas/agent.py
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.api.schemas.common import IdempotencyKey, PhoneNumber


class AgentSlotOut(BaseModel):
    slot_id: UUID
    agent_ref: str
    agent_name: str
    starts_at: datetime
    ends_at: datetime
    languages: list[str]
    skills: list[str]
    timezone: str
    delivery_channel: str


class BookCallbackRequest(BaseModel):
    customer_id: UUID
    phone: PhoneNumber
    slot_id: UUID
    reason: str = Field(min_length=2, max_length=500)
    idempotency_key: IdempotencyKey


class CancelCallbackRequest(BaseModel):
    phone: PhoneNumber
    idempotency_key: IdempotencyKey


class CallbackOut(BaseModel):
    ticket_id: str
    customer_id: UUID
    slot_id: UUID
    status: str
    language: str
    reason: str | None
    agent_name: str | None
    starts_at: datetime | None
    ends_at: datetime | None
    created_at: datetime | None
    cancelled_at: datetime | None
