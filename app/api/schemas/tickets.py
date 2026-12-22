# app/api/schemas/tickets.py
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class TicketOut(BaseModel):
    ticket_id: str
    ticket_type: Literal["callback", "support"]
    customer_id: UUID
    status: str
    subject: str | None
    summary: str | None
    priority: str | None
    category: str | None
    reason: str | None
    callback_reference: str | None
    slot_id: UUID | None
    agent_name: str | None
    starts_at: datetime | None
    ends_at: datetime | None
    opened_at: datetime | None
    updated_at: datetime | None
