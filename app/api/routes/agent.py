# app/api/routes/agent.py
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Path, Query, status
from fastapi.exceptions import RequestValidationError

from app.api.dependencies import BillingServiceDep, CallbackServiceDep
from app.api.schemas.agent import (
    AgentSlotOut,
    BookCallbackRequest,
    CallbackOut,
    CancelCallbackRequest,
)
from app.api.schemas.errors import INVALID_INPUT, ErrorResponse
from app.services.billing import phone_digits
from app.services.tickets import callback_out

router = APIRouter(prefix="/agent", tags=["agent"], responses=INVALID_INPUT)
TicketId = Annotated[str, Path(min_length=3, max_length=100)]


@router.get("/slots")
async def agent_slots(
    callbacks: CallbackServiceDep,
    date_from: date = Query(description="First UTC date, inclusive"),
    date_to: date = Query(description="Last UTC date, inclusive"),
    language: str | None = Query(default=None, description="Required agent language, for example ar or en"),
    skill: str | None = Query(default=None, description="Required agent skill, for example billing"),
) -> list[AgentSlotOut]:
    """List free human-agent callback slots in an inclusive UTC date range of at most 31 days."""
    if date_to < date_from:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "date_to"),
              "msg": "date_to must not be before date_from", "input": date_to}]
        )
    if (date_to - date_from).days > 30:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "date_to"),
              "msg": "The date range must cover at most 31 days", "input": date_to}]
        )
    slots = await callbacks.free_slots(date_from, date_to)
    if language:
        slots = [slot for slot in slots if language in (slot.languages or [])]
    if skill:
        slots = [slot for slot in slots if skill in (slot.skills or [])]
    return [
        AgentSlotOut(
            slot_id=slot.id,
            agent_ref=slot.agent_ref,
            agent_name=slot.agent_name,
            starts_at=slot.starts_at,
            ends_at=slot.ends_at,
            languages=slot.languages or [],
            skills=slot.skills or [],
            timezone=slot.timezone,
            delivery_channel=slot.delivery_channel,
        )
        for slot in slots
    ]


@router.post(
    "/book",
    status_code=status.HTTP_201_CREATED,
    responses={
        404: {"model": ErrorResponse, "description": "No matching customer, phone, or agent slot"},
        409: {"model": ErrorResponse, "description": "Slot booked or conflicting idempotency key"},
    },
)
async def book_callback(
    request: BookCallbackRequest,
    billing: BillingServiceDep,
    callbacks: CallbackServiceDep,
) -> CallbackOut:
    """Book a free agent slot for a customer after the customer has confirmed the callback."""
    customer = await billing.verify_customer_phone(request.customer_id, request.phone)
    callback = await callbacks.book(
        customer_id=request.customer_id,
        agent_slot_id=request.slot_id,
        language=customer.preferred_language,
        reason=request.reason,
        idempotency_key=request.idempotency_key,
    )
    return CallbackOut(**callback_out(callback))


@router.delete(
    "/book/{ticket_id}",
    responses={
        404: {"model": ErrorResponse, "description": "No matching callback or phone"},
        409: {"model": ErrorResponse, "description": "Already cancelled or conflicting idempotency key"},
    },
)
async def cancel_callback(
    ticket_id: TicketId,
    request: CancelCallbackRequest,
    billing: BillingServiceDep,
    callbacks: CallbackServiceDep,
) -> CallbackOut:
    """Cancel a callback using its ticket/reference and a phone sent in the JSON body."""
    last4 = phone_digits(request.phone)[-4:]
    callback = await callbacks.resolve_cancel_target(ticket_id, last4)
    await billing.verify_customer_phone(callback.customer_id, request.phone)
    cancelled = await callbacks.cancel(
        callback,
        ticket_id=callback.reference,
        phone_last4=last4,
        idempotency_key=request.idempotency_key,
    )
    return CallbackOut(**callback_out(cancelled))
