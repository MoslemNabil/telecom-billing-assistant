# app/api/routes/offers.py
from fastapi import APIRouter

from app.api.dependencies import BillingServiceDep
from app.api.schemas.offers import OfferOut

router = APIRouter(prefix="/offers", tags=["offers"])


@router.get("")
async def list_offers(billing: BillingServiceDep) -> list[OfferOut]:
    """List currently active offers and their published terms."""
    offers = await billing.list_active_offers()
    return [
        OfferOut(
            offer_id=offer.id,
            code=offer.code,
            version=offer.version,
            title_en=offer.title_en,
            title_ar=offer.title_ar,
            description_en=offer.description_en,
            description_ar=offer.description_ar,
            valid_from=offer.valid_from,
            valid_to=offer.valid_to,
            discount_terms=offer.discount_terms or {},
        )
        for offer in offers
    ]
