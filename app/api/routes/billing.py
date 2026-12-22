# app/api/routes/billing.py
from uuid import UUID

from fastapi import APIRouter

from app.api.dependencies import BillingServiceDep
from app.api.schemas.billing import BillOut
from app.api.schemas.common import PhoneAccess
from app.api.schemas.errors import INVALID_INPUT, ErrorResponse
from app.core.errors import NotFoundError

router = APIRouter(prefix="/billing", tags=["billing"], responses=INVALID_INPUT)


@router.get(
    "/{customer_id}/current",
    responses={
        404: {"model": ErrorResponse, "description": "No customer, current bill, or phone match"},
    },
)
async def current_bill(
    customer_id: UUID,
    access: PhoneAccess,
    billing: BillingServiceDep,
) -> BillOut:
    """Return the customer's latest bill and every line.

    The phone is verified against the customer and sent in the JSON body only.
    """
    await billing.verify_customer_phone(customer_id, access.phone)
    result = await billing.get_bill_details(customer_id, None)
    if not result["found"]:
        raise NotFoundError("There is no current bill for this customer.")
    return BillOut(**result["bills"][0])
