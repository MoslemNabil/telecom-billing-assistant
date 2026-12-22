# app/db/callbacks.py
"""The two callback writes, with safe row locking and idempotent transactions.

Reserving a callback locks the agent slot, checks an idempotency key, and inserts the callback in
one transaction. Cancelling locks the callback row, checks ownership, and marks it
cancelled in one transaction. Read-side services can call ``get_callback`` too.
"""
import logging
import secrets
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.errors import ConflictError, NotFoundError
from app.db.models import AgentSlot, Callback

logger = logging.getLogger(__name__)


async def get_callback(session: AsyncSession, reference: str) -> Callback | None:
    """Read one callback with the data needed to describe it safely."""
    query = (
        select(Callback)
        .where(Callback.reference == reference)
        .options(
            joinedload(Callback.customer),
            joinedload(Callback.agent_slot),
            joinedload(Callback.ticket),
        )
    )
    return await session.scalar(query)


def _same_request(
    earlier: Callback,
    *,
    agent_slot_id: UUID,
    customer_id: UUID,
    language: str,
    reason_code: str | None,
    reason_text: str | None,
    ticket_id: UUID | None,
) -> bool:
    return (
        earlier.customer_id == customer_id
        and earlier.agent_slot_id == agent_slot_id
        and earlier.language == language
        and earlier.reason_code == reason_code
        and earlier.reason_text == reason_text
        and earlier.ticket_id == ticket_id
    )


async def book_callback(
    session: AsyncSession,
    *,
    agent_slot_id: UUID,
    customer_id: UUID,
    language: str,
    idempotency_key: str,
    reason_code: str | None = None,
    reason_text: str | None = None,
    ticket_id: UUID | None = None,
) -> Callback:
    """Reserve one free agent slot, idempotently and without duplicate callbacks.

    The slot row is locked first. A retry with the same key returns the original
    callback when it carries the same request details, and conflicts otherwise.
    """
    if not idempotency_key:
        raise ValueError("idempotency_key is required")

    try:
        async with session.begin():
            # SELECT ... FOR UPDATE: anyone else reserving this slot waits for our commit.
            slot = await session.scalar(
                select(AgentSlot).where(AgentSlot.id == agent_slot_id).with_for_update()
            )
            if slot is None:
                raise NotFoundError(f"There is no agent slot {agent_slot_id}.")

            # A retry of an earlier request gets the same callback, never a second one.
            earlier = await session.scalar(
                select(Callback).where(Callback.idempotency_key == idempotency_key)
            )
            if earlier is not None:
                if not _same_request(
                    earlier,
                    agent_slot_id=agent_slot_id,
                    customer_id=customer_id,
                    language=language,
                    reason_code=reason_code,
                    reason_text=reason_text,
                    ticket_id=ticket_id,
                ):
                    raise ConflictError(
                        "This Idempotency-Key was already used for a different callback."
                    )
                reference = earlier.reference
            else:
                # With the slot locked, no one can take it between this check and our insert.
                already_booked = await session.scalar(
                    select(Callback.id).where(
                        Callback.agent_slot_id == agent_slot_id,
                        Callback.status == "booked",
                    )
                )
                if already_booked is not None:
                    raise ConflictError(
                        "This agent slot is already booked. Please choose another one."
                    )

                callback = Callback(
                    reference=f"CBK-{secrets.token_hex(3).upper()}",
                    agent_slot_id=agent_slot_id,
                    customer_id=customer_id,
                    language=language,
                    reason_code=reason_code,
                    reason_text=reason_text,
                    ticket_id=ticket_id,
                    idempotency_key=idempotency_key,
                )
                session.add(callback)
                reference = callback.reference
    except IntegrityError:
        # Two requests with the same key can race on different slots. The unique key
        # makes one lose; return the winning callback if it is the same request.
        earlier = await session.scalar(
            select(Callback).where(Callback.idempotency_key == idempotency_key)
        )
        if earlier is None:
            raise
        if not _same_request(
            earlier,
            agent_slot_id=agent_slot_id,
            customer_id=customer_id,
            language=language,
            reason_code=reason_code,
            reason_text=reason_text,
            ticket_id=ticket_id,
        ):
            raise ConflictError(
                "This Idempotency-Key was already used for a different callback."
            ) from None
        reference = earlier.reference

    logger.info("Callback %s booked", reference)
    return await get_callback(session, reference)


async def cancel_callback(
    session: AsyncSession,
    *,
    reference: str,
    customer_id: UUID,
    identity_verification_id: str,
    idempotency_key: str,
) -> Callback:
    """Cancel an owned callback once, using an idempotency key for safe retries.

    The identity proof is already verified by the caller. The database layer only
    requires its non-empty identifier so the cancellation has an audit trail.
    """
    if not identity_verification_id:
        raise ValueError("identity_verification_id is required to cancel a callback")
    if not idempotency_key:
        raise ValueError("idempotency_key is required to cancel a callback")

    try:
        async with session.begin():
            # Lock the callback's row: no other cancellation can race us.
            callback = await session.scalar(
                select(Callback).where(Callback.reference == reference).with_for_update()
            )
            if callback is None or callback.customer_id != customer_id:
                # Same answer for "doesn't exist" and "not yours": do not reveal references.
                raise NotFoundError(f"There is no callback {reference} for this customer.")

            if callback.status == "cancelled":
                if callback.cancellation_idempotency_key != idempotency_key:
                    raise ConflictError("This callback is already cancelled.")
            elif callback.status == "booked":
                callback.status = "cancelled"
                callback.cancelled_at = datetime.now(UTC)
                callback.identity_verification_id = identity_verification_id
                callback.cancellation_idempotency_key = idempotency_key
            else:
                raise ConflictError(
                    f"Callback {reference} is {callback.status} and cannot be cancelled."
                )
    except IntegrityError:
        earlier = await session.scalar(
            select(Callback).where(
                Callback.cancellation_idempotency_key == idempotency_key
            )
        )
        if earlier is None:
            raise
        if earlier.reference != reference:
            raise ConflictError(
                "This Idempotency-Key was already used for a different callback."
            ) from None

    logger.info("Callback %s cancelled", reference)
    return await get_callback(session, reference)
