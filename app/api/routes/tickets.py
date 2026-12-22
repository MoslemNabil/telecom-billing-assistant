# app/api/routes/tickets.py
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path

from app.api.dependencies import BillingServiceDep, TicketServiceDep
from app.api.schemas.common import PhoneAccess
from app.api.schemas.errors import INVALID_INPUT, ErrorResponse
from app.api.schemas.tickets import TicketOut

router = APIRouter(prefix="/tickets", tags=["tickets"], responses=INVALID_INPUT)
TicketId = Annotated[str, Path(min_length=3, max_length=100)]


@router.get(
    "/{ticket_id}",
    responses={404: {"model": ErrorResponse, "description": "No ticket or phone match"}},
)
async def get_ticket(
    ticket_id: TicketId,
    access: PhoneAccess,
    billing: BillingServiceDep,
    tickets: TicketServiceDep,
) -> TicketOut:
    """Read a callback ticket or imported support ticket after verifying the customer's phone.

    The phone is read from the JSON body, never from a URL path or query parameter.
    """
    view = await tickets.get(ticket_id)
    await billing.verify_customer_phone(UUID(view["customer_id"]), access.phone)
    return TicketOut(**view)
