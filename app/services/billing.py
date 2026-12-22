# app/services/billing.py
"""Read-only telecom account queries used by the agent's billing tools."""
import json
import re
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import NotFoundError
from app.db.models import Bill, Customer, Offer
from app.services.citations import evidence


def phone_digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)


def month_bounds(month: str) -> tuple[date, date]:
    """The first day of ``month`` and the first day of the following month."""
    try:
        year_text, month_text = month.split("-")
        year, month_number = int(year_text), int(month_text)
        start = date(year, month_number, 1)
    except (ValueError, TypeError) as error:
        raise ValueError("month must look like YYYY-MM") from error
    end = date(year + 1, 1, 1) if month_number == 12 else date(year, month_number + 1, 1)
    return start, end


def _line_dict(line) -> dict:
    return {
        "bill_line_id": str(line.id),
        "line_no": line.line_no,
        "kind": line.kind,
        "description_en": line.description_en,
        "description_ar": line.description_ar,
        "quantity": str(line.quantity),
        "unit": line.unit,
        "unit_price": str(line.unit_price) if line.unit_price is not None else None,
        "amount": str(line.amount),
        "tax_amount": str(line.tax_amount),
        "offer_id": str(line.offer_id) if line.offer_id else None,
    }


def _bill_evidence(bill: Bill) -> dict:
    return evidence(
        label=f"Bill {bill.external_bill_id}, period {bill.period_start} to {bill.period_end}",
        excerpt=(
            f"Status {bill.status}; subtotal {bill.subtotal} {bill.currency}; "
            f"discount {bill.discount_total}; tax {bill.tax_total}; "
            f"total due {bill.total_due}; balance due {bill.balance_due}."
        ),
        citation={
            "source_kind": "bill",
            "bill_id": str(bill.id),
            "bill_external_id": bill.external_bill_id,
            "period_start": bill.period_start.isoformat(),
            "period_end": bill.period_end.isoformat(),
            "issued_on": bill.issued_on.isoformat(),
            "due_on": bill.due_on.isoformat(),
        },
    )


def _line_evidence(bill: Bill, line) -> dict:
    return evidence(
        label=f"Bill {bill.external_bill_id}, line {line.line_no}: {line.description_en}",
        excerpt=(
            f"{line.kind} line: {line.amount} {bill.currency}; quantity {line.quantity} "
            f"{line.unit or ''}; description: {line.description_en}."
        ),
        citation={
            "source_kind": "bill_line",
            "bill_line_id": str(line.id),
            "bill_id": str(bill.id),
            "bill_external_id": bill.external_bill_id,
            "bill_line_no": line.line_no,
            "line_kind": line.kind,
        },
    )


def _offer_evidence(offer: Offer) -> dict:
    return evidence(
        label=f"Offer {offer.code}, version {offer.version}: {offer.title_en}",
        excerpt=(
            f"{offer.description_en} Terms: "
            f"{json.dumps(offer.discount_terms, ensure_ascii=False, default=str)}."
        ),
        citation={
            "source_kind": "offer",
            "offer_id": str(offer.id),
            "offer_code": offer.code,
            "offer_version": offer.version,
            "valid_from": offer.valid_from.isoformat(),
            "valid_to": offer.valid_to.isoformat() if offer.valid_to else None,
        },
    )


class BillingService:
    """Billing, usage and offer-eligibility reads. It exposes no billing write operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_customer(self, customer_id: UUID) -> Customer:
        customer = await self.session.get(Customer, customer_id)
        if customer is None:
            raise NotFoundError("There is no customer with that id.")
        return customer

    async def get_customer_by_phone(self, phone: str) -> Customer:
        """Resolve the customer from a phone supplied in a JSON body."""
        digits = phone_digits(phone)
        customers = list(
            await self.session.scalars(
                select(Customer).where(Customer.is_active.is_(True))
            )
        )
        matches = [
            customer
            for customer in customers
            if phone_digits(customer.phone_e164) == digits
        ]
        if len(matches) != 1:
            raise NotFoundError("There is no customer with that phone number.")
        return matches[0]

    async def verify_customer_phone(self, customer_id: UUID, phone: str) -> Customer:
        """Verify body-supplied phone ownership without putting the phone in a URL."""
        customer = await self.get_customer(customer_id)
        if phone_digits(customer.phone_e164) != phone_digits(phone):
            raise NotFoundError("There is no customer with that phone number.")
        return customer

    async def list_active_offers(self) -> list[Offer]:
        today = date.today()
        query = (
            select(Offer)
            .where(
                Offer.is_active.is_(True),
                Offer.valid_from <= today,
                or_(Offer.valid_to.is_(None), Offer.valid_to >= today),
            )
            .order_by(Offer.code, Offer.version)
        )
        return list(await self.session.scalars(query))

    async def get_bill_details(self, customer_id: UUID, month: str | None = None) -> dict:
        await self.get_customer(customer_id)
        query = (
            select(Bill)
            .where(Bill.customer_id == customer_id)
            .options(selectinload(Bill.lines))
            .order_by(Bill.period_start.desc(), Bill.issued_on.desc())
        )
        if month is None:
            query = query.limit(1)
        else:
            start, end = month_bounds(month)
            query = query.where(Bill.period_start >= start, Bill.period_start < end)

        bills = list(await self.session.scalars(query))
        if not bills:
            return {
                "found": False,
                "customer_id": str(customer_id),
                "month": month,
                "bills": [],
                "evidence": [],
                "message": "No bill was found for that customer and month.",
            }

        rows, citations = [], []
        for bill in bills:
            lines = sorted(bill.lines, key=lambda line: line.line_no)
            rows.append(
                {
                    "bill_id": str(bill.id),
                    "external_bill_id": bill.external_bill_id,
                    "period_start": bill.period_start.isoformat(),
                    "period_end": bill.period_end.isoformat(),
                    "issued_on": bill.issued_on.isoformat(),
                    "due_on": bill.due_on.isoformat(),
                    "currency": bill.currency,
                    "subtotal": str(bill.subtotal),
                    "discount_total": str(bill.discount_total),
                    "tax_total": str(bill.tax_total),
                    "total_due": str(bill.total_due),
                    "amount_paid": str(bill.amount_paid),
                    "balance_due": str(bill.balance_due),
                    "status": bill.status,
                    "lines": [_line_dict(line) for line in lines],
                }
            )
            citations.append(_bill_evidence(bill))
            citations.extend(_line_evidence(bill, line) for line in lines)

        return {
            "found": True,
            "customer_id": str(customer_id),
            "month": month,
            "bills": rows,
            "evidence": citations,
        }

    async def get_usage_summary(self, customer_id: UUID, month: str) -> dict:
        await self.get_customer(customer_id)
        start, end = month_bounds(month)
        query = (
            select(Bill)
            .where(
                Bill.customer_id == customer_id,
                Bill.period_start >= start,
                Bill.period_start < end,
            )
            .options(selectinload(Bill.lines))
            .order_by(Bill.period_start)
        )
        bills = list(await self.session.scalars(query))
        usage = [
            (bill, line)
            for bill in bills
            for line in sorted(bill.lines, key=lambda item: item.line_no)
            if line.kind == "usage"
        ]
        if not usage:
            return {
                "found": False,
                "customer_id": str(customer_id),
                "month": month,
                "usage": [],
                "total_amount": None,
                "evidence": [],
                "message": "No usage line was found for that customer and month.",
            }

        rows, citations = [], []
        total = Decimal("0.00")
        for bill, line in usage:
            total += line.amount
            rows.append(
                {
                    "bill_external_id": bill.external_bill_id,
                    "bill_line_id": str(line.id),
                    "line_no": line.line_no,
                    "description_en": line.description_en,
                    "description_ar": line.description_ar,
                    "quantity": str(line.quantity),
                    "unit": line.unit,
                    "amount": str(line.amount),
                    "currency": bill.currency,
                }
            )
            citations.append(_line_evidence(bill, line))

        return {
            "found": True,
            "customer_id": str(customer_id),
            "month": month,
            "usage": rows,
            "total_amount": str(total),
            "currency": bills[0].currency,
            "evidence": citations,
        }

    async def check_offer_eligibility(self, customer_id: UUID, offer_id: UUID) -> dict:
        customer = await self.get_customer(customer_id)
        offer = await self.session.get(Offer, offer_id)
        if offer is None:
            raise NotFoundError("There is no offer with that id.")

        eligible, reasons = self._evaluate_offer(customer, offer)
        return {
            "customer_id": str(customer_id),
            "offer_id": str(offer.id),
            "offer_code": offer.code,
            "offer_version": offer.version,
            "offer_title_en": offer.title_en,
            "offer_title_ar": offer.title_ar,
            "eligible": eligible,
            "reasons": reasons,
            "evidence": [_offer_evidence(offer)],
        }

    @staticmethod
    def _evaluate_offer(customer: Customer, offer: Offer) -> tuple[bool | None, list[str]]:
        today = date.today()
        reasons: list[str] = []
        if not offer.is_active:
            return False, ["The offer is not active."]
        if today < offer.valid_from:
            return False, [f"The offer starts on {offer.valid_from}."]
        if offer.valid_to is not None and today > offer.valid_to:
            return False, [f"The offer ended on {offer.valid_to}."]

        rules = offer.eligibility_rules or {}
        if "all" in rules:
            checks = [BillingService._check_rule(customer, rule) for rule in rules["all"]]
            if any(result is False for result, _ in checks):
                eligible = False
            elif any(result is None for result, _ in checks):
                eligible = None
            else:
                eligible = True
            reasons = [reason for _, reason in checks]
            return eligible, reasons
        if "any" in rules:
            checks = [BillingService._check_rule(customer, rule) for rule in rules["any"]]
            if any(result is True for result, _ in checks):
                eligible = True
            elif any(result is None for result, _ in checks):
                eligible = None
            else:
                eligible = False
            reasons = [reason for _, reason in checks]
            return eligible, reasons
        return None, ["The offer has no supported eligibility rules; I cannot determine eligibility."]

    @staticmethod
    def _check_rule(customer: Customer, rule: dict) -> tuple[bool | None, str]:
        if not isinstance(rule, dict):
            return None, "Unsupported eligibility rule."
        field = rule.get("field")
        op = rule.get("op")
        if field not in {"is_active", "plan_code", "segment", "region", "tenure_start"}:
            return None, f"Unsupported eligibility field {field!r}."
        actual = getattr(customer, field, None)
        expected = rule.get("values") if op == "in" else rule.get("value")

        try:
            if op == "eq":
                result = actual == expected
            elif op == "in":
                result = isinstance(expected, list) and actual in expected
            elif op in {"gt", "gte", "lt", "lte"}:
                left, right = actual, expected
                if isinstance(actual, date) and isinstance(expected, str):
                    right = date.fromisoformat(expected)
                result = {
                    "gt": lambda: left > right,
                    "gte": lambda: left >= right,
                    "lt": lambda: left < right,
                    "lte": lambda: left <= right,
                }[op]()
            else:
                return None, f"Unsupported eligibility operator {op!r}."
        except (TypeError, ValueError):
            return None, f"Could not compare {field!r} using {op!r}."

        if result:
            return True, f"Rule met: {field} {op} {expected}."
        return False, f"Rule not met: {field} {op} {expected}."
