# app/services/callbacks.py
"""Read-side callback queries plus the two guarded callback writes."""
import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.errors import ConflictError, NotFoundError
from app.db import callbacks as callback_writes
from app.db.models import AgentSlot, Callback, Ticket


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def phone_last4_proof(customer_id: UUID, ticket_id: str, phone_last4: str) -> str:
    """A non-secret audit marker for a successful last-four identity check."""
    digest = hashlib.sha256(
        f"{customer_id}|{ticket_id}|{phone_last4}".encode("utf-8")
    ).hexdigest()[:24]
    return f"phone_last4:{digest}"


class CallbackService:
    """Callback availability, cancellation lookup, and the two service-level writes."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def free_slots(self, start_day: date, end_day: date) -> list[AgentSlot]:
        """Free slots whose start time falls inside this inclusive UTC date range."""
        start_at = _day_start(start_day)
        end_at = _day_start(end_day + timedelta(days=1))
        query = (
            select(AgentSlot)
            .outerjoin(
                Callback,
                and_(
                    Callback.agent_slot_id == AgentSlot.id,
                    Callback.status == "booked",
                ),
            )
            .where(
                AgentSlot.starts_at >= start_at,
                AgentSlot.starts_at < end_at,
                Callback.id.is_(None),
            )
            .order_by(AgentSlot.starts_at, AgentSlot.agent_name)
        )
        return list(await self.session.scalars(query))

    async def get_slot(self, slot_id: UUID) -> AgentSlot:
        slot = await self.session.get(AgentSlot, slot_id)
        if slot is None:
            raise NotFoundError(f"There is no agent slot {slot_id}.")
        return slot

    async def is_booked(self, slot_id: UUID) -> bool:
        return (
            await self.session.scalar(
                select(Callback.id).where(
                    Callback.agent_slot_id == slot_id,
                    Callback.status == "booked",
                )
            )
            is not None
        )

    async def resolve_cancel_target(self, ticket_id: str, phone_last4: str) -> Callback:
        """Resolve a callback reference or external ticket ID and verify the phone suffix."""
        query = (
            select(Callback)
            .where(
                or_(
                    Callback.reference == ticket_id,
                    Callback.ticket.has(Ticket.external_ticket_id == ticket_id),
                )
            )
            .options(
                joinedload(Callback.customer),
                joinedload(Callback.agent_slot),
                joinedload(Callback.ticket),
            )
            .order_by(Callback.created_at.desc())
        )
        matches = list(await self.session.scalars(query))
        if not matches:
            raise NotFoundError("There is no callback for that ticket reference.")

        exact = [callback for callback in matches if callback.reference == ticket_id]
        candidates = exact or matches
        if len(candidates) != 1:
            raise ConflictError(
                "More than one callback is linked to that ticket. Use the callback reference."
            )

        callback = candidates[0]
        digits = re.sub(r"\D", "", callback.customer.phone_e164)
        if len(digits) < 4 or digits[-4:] != phone_last4:
            # Same answer for "not found" and "verification failed".
            raise NotFoundError("There is no matching callback for that ticket and phone verification.")
        return callback

    async def book(
        self,
        *,
        customer_id: UUID,
        agent_slot_id: UUID,
        language: str,
        reason: str,
        idempotency_key: str,
    ) -> Callback:
        if self.session.in_transaction():
            await self.session.commit()
        return await callback_writes.book_callback(
            self.session,
            agent_slot_id=agent_slot_id,
            customer_id=customer_id,
            language=language,
            reason_text=reason,
            idempotency_key=idempotency_key,
        )

    async def cancel(
        self,
        callback: Callback,
        *,
        ticket_id: str,
        phone_last4: str,
        idempotency_key: str,
    ) -> Callback:
        if self.session.in_transaction():
            await self.session.commit()
        return await callback_writes.cancel_callback(
            self.session,
            reference=callback.reference,
            customer_id=callback.customer_id,
            identity_verification_id=phone_last4_proof(
                callback.customer_id, ticket_id, phone_last4
            ),
            idempotency_key=idempotency_key,
        )
