# app/api/schemas/offers.py
from datetime import date
from uuid import UUID

from pydantic import BaseModel


class OfferOut(BaseModel):
    offer_id: UUID
    code: str
    version: str
    title_en: str
    title_ar: str
    description_en: str
    description_ar: str
    valid_from: date
    valid_to: date | None
    discount_terms: dict
