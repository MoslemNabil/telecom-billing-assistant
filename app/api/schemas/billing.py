# app/api/schemas/billing.py
from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel


class BillLineOut(BaseModel):
    bill_line_id: UUID
    line_no: int
    kind: str
    description_en: str
    description_ar: str
    quantity: Decimal
    unit: str | None
    unit_price: Decimal | None
    amount: Decimal
    tax_amount: Decimal
    offer_id: UUID | None


class BillOut(BaseModel):
    bill_id: UUID
    external_bill_id: str
    period_start: date
    period_end: date
    issued_on: date
    due_on: date
    currency: str
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    total_due: Decimal
    amount_paid: Decimal
    balance_due: Decimal
    status: str
    lines: list[BillLineOut]
