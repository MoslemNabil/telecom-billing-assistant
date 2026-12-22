# app/services/tickets.py
"""Read-only views of callback tickets and imported support tickets."""
import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.errors import NotFoundError
from app.db.models import Callback, Ticket


def _callback_ticket(callback: Callback) -> dict:
    slot = callback.agent_slot
    return {
        "ticket_id": callback.reference,
        "ticket_type": "callback",
        "customer_id": str(callback.customer_id),
        "status": callback.status,
        "subject": "Callback",
        "summary": callback.reason_text,
        "priority": None,
        "category": "callback",
        "reason": callback.reason_text,
        "callback_reference": callback.reference,
        "slot_id": str(callback.agent_slot_id),
        "agent_name": slot.agent_name if slot else None,
        "starts_at": slot.starts_at if slot else None,
        "ends_at": slot.ends_at if slot else None,
        "opened_at": callback.created_at,
        "updated_at": callback.cancelled_at or callback.created_at,
    }


def _support_ticket(ticket: Ticket) -> dict:
    return {
        "ticket_id": ticket.external_ticket_id,
        "ticket_type": "support",
        "customer_id": str(ticket.customer_id),
        "status": ticket.status,
        "subject": ticket.subject,
        "summary": ticket.summary,
        "priority": ticket.priority,
        "category": ticket.category,
        "reason": None,
        "callback_reference": None,
        "slot_id": None,
        "agent_name": None,
        "starts_at": None,
        "ends_at": None,
        "opened_at": ticket.opened_at,
        "updated_at": ticket.updated_at,
    }


class TicketService:
    """Resolve a callback reference or an imported support-ticket id to one read-only view."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, ticket_id: str) -> dict:
        callback = await self.session.scalar(
            select(Callback)
            .where(Callback.reference == ticket_id)
            .options(joinedload(Callback.agent_slot))
        )
        if callback is not None:
            return _callback_ticket(callback)

        conditions = [Ticket.external_ticket_id == ticket_id]
        try:
            conditions.append(Ticket.id == uuid.UUID(ticket_id))
        except ValueError:
            pass
        ticket = await self.session.scalar(select(Ticket).where(or_(*conditions)))
        if ticket is None:
            raise NotFoundError("There is no ticket with that id.")
        return _support_ticket(ticket)


def callback_out(callback: Callback) -> dict:
    """The response for the direct callback write endpoints."""
    slot = callback.agent_slot
    return {
        "ticket_id": callback.reference,
        "customer_id": str(callback.customer_id),
        "slot_id": str(callback.agent_slot_id),
        "status": callback.status,
        "language": callback.language,
        "reason": callback.reason_text,
        "agent_name": slot.agent_name if slot else None,
        "starts_at": slot.starts_at if slot else None,
        "ends_at": slot.ends_at if slot else None,
        "created_at": callback.created_at,
        "cancelled_at": callback.cancelled_at,
    }
