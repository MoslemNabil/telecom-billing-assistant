# app/db/setup.py
"""Create the telecom tables and seed a small, safe demonstration dataset.

    uv run python -m app.db.setup

Use a fresh database for this version: ``Base.metadata.create_all`` adds the new
tables but does not drop or migrate the old clinic tables.

Safe to run again: the seed uses stable UUIDs, external IDs and slot timestamps,
so it never adds the same sample row twice.
"""
import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.db.database import check_database, make_engine, make_sessions
from app.db.models import (
    AgentSlot,
    Base,
    Bill,
    BillLine,
    Customer,
    Offer,
)

DAYS_AHEAD = 14


def seed_id(kind: str, key: str) -> uuid.UUID:
    """A stable UUID for a sample row, so rerunning setup is safe."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"telecom-billing-assistant:{kind}:{key}")


CUSTOMERS = [
    {
        "external_id": "CUST-0001",
        "full_name": "Nora Ahmed",
        "full_name_ar": "نورة أحمد",
        "preferred_language": "en",
        "phone_e164": "+201000000001",
        "email": "nora.ahmed@example.test",
        "plan_code": "FIBER-200",
        "segment": "consumer",
        "region": "Cairo",
        "tenure_start": date(2022, 3, 15),
        "is_active": True,
    },
    {
        "external_id": "CUST-0002",
        "full_name": "Karim Hassan",
        "full_name_ar": "كريم حسن",
        "preferred_language": "ar",
        "phone_e164": "+201000000002",
        "email": "karim.hassan@example.test",
        "plan_code": "FIBER-500",
        "segment": "consumer",
        "region": "Giza",
        "tenure_start": date(2021, 8, 1),
        "is_active": True,
    },
    {
        "external_id": "CUST-0003",
        "full_name": "Salma Fawzy",
        "full_name_ar": "سلمى فوزي",
        "preferred_language": "en",
        "phone_e164": "+201000000003",
        "email": "salma.fawzy@example.test",
        "plan_code": "MOBILE-100",
        "segment": "business",
        "region": "Alexandria",
        "tenure_start": date(2024, 1, 10),
        "is_active": True,
    },
]

OFFERS = [
    {
        "code": "BUNDLE-SAVE-50",
        "version": "2026-v1",
        "title_en": "Bundle Saver 50",
        "title_ar": "توفير الحزمة 50",
        "description_en": "Save 50 EGP per month for three months on an eligible bundle.",
        "description_ar": "وفّر 50 جنيهًا شهريًا لمدة ثلاثة أشهر على الحزمة المؤهلة.",
        "valid_from": date(2026, 1, 1),
        "valid_to": date(2027, 12, 31),
        "is_active": True,
        "discount_terms": {"discount_egp": 50, "months": 3},
        "eligibility_rules": {
            "all": [
                {"field": "is_active", "op": "eq", "value": True},
                {"field": "plan_code", "op": "in", "values": ["FIBER-200", "FIBER-500"]},
            ]
        },
    },
    {
        "code": "FIBER-UPGRADE-100",
        "version": "2026-v1",
        "title_en": "Fiber Upgrade Reward",
        "title_ar": "مكافأة ترقية الألياف",
        "description_en": "A 100 EGP monthly credit for six months after upgrading to FIBER-500.",
        "description_ar": "رصيد شهري بقيمة 100 جنيه لمدة ستة أشهر بعد الترقية إلى FIBER-500.",
        "valid_from": date(2026, 1, 1),
        "valid_to": date(2027, 12, 31),
        "is_active": True,
        "discount_terms": {"discount_egp": 100, "months": 6},
        "eligibility_rules": {
            "all": [
                {"field": "is_active", "op": "eq", "value": True},
                {"field": "plan_code", "op": "in", "values": ["FIBER-200"]},
            ]
        },
    },
    {
        "code": "FAMILY-SIM-3",
        "version": "2026-v1",
        "title_en": "Family SIM bundle",
        "title_ar": "حزمة شرائح العائلة",
        "description_en": "Add up to three mobile lines to a home fiber account for 250 EGP per month.",
        "description_ar": "أضف حتى ثلاثة خطوط هاتف محمول إلى حساب الألياف المنزلي مقابل 250 جنيهًا شهريًا.",
        "valid_from": date(2026, 1, 1),
        "valid_to": date(2027, 12, 31),
        "is_active": True,
        "discount_terms": {"monthly_price_egp": 250, "max_lines": 3},
        "eligibility_rules": {
            "all": [
                {"field": "is_active", "op": "eq", "value": True},
                {"field": "segment", "op": "eq", "value": "consumer"},
            ]
        },
    },
]

BILLS = [
    {
        "external_bill_id": "BILL-2026-11-0001",
        "customer_external_id": "CUST-0001",
        "period_start": date(2026, 11, 1),
        "period_end": date(2026, 11, 30),
        "issued_on": date(2026, 12, 1),
        "due_on": date(2026, 12, 15),
        "currency": "EGP",
        "subtotal": Decimal("620.00"),
        "discount_total": Decimal("50.00"),
        "tax_total": Decimal("79.80"),
        "total_due": Decimal("649.80"),
        "amount_paid": Decimal("0.00"),
        "balance_due": Decimal("649.80"),
        "status": "issued",
    },
    {
        "external_bill_id": "BILL-2026-10-0002",
        "customer_external_id": "CUST-0002",
        "period_start": date(2026, 10, 1),
        "period_end": date(2026, 10, 31),
        "issued_on": date(2026, 11, 1),
        "due_on": date(2026, 11, 15),
        "currency": "EGP",
        "subtotal": Decimal("700.00"),
        "discount_total": Decimal("40.00"),
        "tax_total": Decimal("92.40"),
        "total_due": Decimal("752.40"),
        "amount_paid": Decimal("752.40"),
        "balance_due": Decimal("0.00"),
        "status": "paid",
    },
]

BILL_LINES = [
    {
        "bill_external_id": "BILL-2026-11-0001",
        "line_no": 1,
        "kind": "subscription",
        "description_en": "Monthly fiber plan — 200 Mbps",
        "description_ar": "خطة الألياف الشهرية — 200 ميجابت/ث",
        "quantity": Decimal("1"),
        "unit": "month",
        "unit_price": Decimal("500.00"),
        "amount": Decimal("500.00"),
        "tax_amount": Decimal("0.00"),
        "details": {"plan_code": "FIBER-200"},
    },
    {
        "bill_external_id": "BILL-2026-11-0001",
        "line_no": 2,
        "kind": "usage",
        "description_en": "International calls",
        "description_ar": "مكالمات دولية",
        "quantity": Decimal("40"),
        "unit": "minute",
        "unit_price": Decimal("3.00"),
        "amount": Decimal("120.00"),
        "tax_amount": Decimal("0.00"),
        "details": {"destination": "international"},
    },
    {
        "bill_external_id": "BILL-2026-11-0001",
        "line_no": 3,
        "kind": "discount",
        "description_en": "Bundle discount",
        "description_ar": "خصم الحزمة",
        "quantity": Decimal("1"),
        "unit": None,
        "unit_price": None,
        "amount": Decimal("-50.00"),
        "tax_amount": Decimal("0.00"),
        "offer_code": "BUNDLE-SAVE-50",
        "details": {"reason": "promotional bundle"},
    },
    {
        "bill_external_id": "BILL-2026-11-0001",
        "line_no": 4,
        "kind": "tax",
        "description_en": "VAT 14%",
        "description_ar": "ضريبة القيمة المضافة 14%",
        "quantity": Decimal("1"),
        "unit": None,
        "unit_price": None,
        "amount": Decimal("79.80"),
        "tax_amount": Decimal("0.00"),
        "details": {"rate": "14%"},
    },
    {
        "bill_external_id": "BILL-2026-10-0002",
        "line_no": 1,
        "kind": "subscription",
        "description_en": "Monthly fiber plan — 500 Mbps",
        "description_ar": "خطة الألياف الشهرية — 500 ميجابت/ث",
        "quantity": Decimal("1"),
        "unit": "month",
        "unit_price": Decimal("600.00"),
        "amount": Decimal("600.00"),
        "tax_amount": Decimal("0.00"),
        "details": {"plan_code": "FIBER-500"},
    },
    {
        "bill_external_id": "BILL-2026-10-0002",
        "line_no": 2,
        "kind": "one_time",
        "description_en": "Extra data add-on",
        "description_ar": "حزمة بيانات إضافية",
        "quantity": Decimal("1"),
        "unit": "pack",
        "unit_price": Decimal("100.00"),
        "amount": Decimal("100.00"),
        "tax_amount": Decimal("0.00"),
        "details": {"data_gb": 50},
    },
    {
        "bill_external_id": "BILL-2026-10-0002",
        "line_no": 3,
        "kind": "discount",
        "description_en": "Bundle discount",
        "description_ar": "خصم الحزمة",
        "quantity": Decimal("1"),
        "unit": None,
        "unit_price": None,
        "amount": Decimal("-40.00"),
        "tax_amount": Decimal("0.00"),
        "details": {"reason": "promotional bundle"},
    },
    {
        "bill_external_id": "BILL-2026-10-0002",
        "line_no": 4,
        "kind": "tax",
        "description_en": "VAT 14%",
        "description_ar": "ضريبة القيمة المضافة 14%",
        "quantity": Decimal("1"),
        "unit": None,
        "unit_price": None,
        "amount": Decimal("92.40"),
        "tax_amount": Decimal("0.00"),
        "details": {"rate": "14%"},
    },
]

AGENTS = [
    {
        "agent_ref": "AG-001",
        "agent_name": "Mariam Support",
        "languages": ["ar", "en"],
        "skills": ["billing", "offers"],
        "timezone": "UTC",
        "hours": [9, 10, 11],
    },
    {
        "agent_ref": "AG-002",
        "agent_name": "Daniel Support",
        "languages": ["en"],
        "skills": ["billing", "technical"],
        "timezone": "UTC",
        "hours": [12, 13, 14],
    },
    {
        "agent_ref": "AG-003",
        "agent_name": "Sara Support",
        "languages": ["ar", "en"],
        "skills": ["billing", "retention"],
        "timezone": "UTC",
        "hours": [10, 11],
    },
]


async def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.DATABASE_URL)
    await check_database(engine)

    # 1. Create pgvector and every table declared by Base.
    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await connection.run_sync(Base.metadata.create_all)

    customer_ids = {
        c["external_id"]: seed_id("customer", c["external_id"]) for c in CUSTOMERS
    }
    offer_ids = {
        (o["code"], o["version"]): seed_id("offer", f"{o['code']}:{o['version']}")
        for o in OFFERS
    }
    bill_ids = {
        b["external_bill_id"]: seed_id("bill", b["external_bill_id"]) for b in BILLS
    }

    async with make_sessions(engine)() as session:
        # 2. Customers. external_id is the natural key used by the billing import.
        for row in CUSTOMERS:
            customer_id = customer_ids[row["external_id"]]
            if await session.get(Customer, customer_id) is None:
                session.add(Customer(id=customer_id, **row))

        # 3. Offers must exist before a bill line can point at one.
        for row in OFFERS:
            offer_id = offer_ids[(row["code"], row["version"])]
            if await session.get(Offer, offer_id) is None:
                session.add(Offer(id=offer_id, **row))
        await session.flush()

        # 4. Bills, then their individually citable lines.
        for row in BILLS:
            bill_id = bill_ids[row["external_bill_id"]]
            if await session.get(Bill, bill_id) is None:
                values = {
                    key: value
                    for key, value in row.items()
                    if key != "customer_external_id"
                }
                session.add(
                    Bill(
                        id=bill_id,
                        customer_id=customer_ids[row["customer_external_id"]],
                        **values,
                    )
                )
        await session.flush()

        for row in BILL_LINES:
            line_id = seed_id(
                "bill-line", f"{row['bill_external_id']}:{row['line_no']}"
            )
            if await session.get(BillLine, line_id) is None:
                values = {
                    key: value
                    for key, value in row.items()
                    if key not in {"bill_external_id", "offer_code"}
                }
                offer_code = row.get("offer_code")
                session.add(
                    BillLine(
                        id=line_id,
                        bill_id=bill_ids[row["bill_external_id"]],
                        offer_id=(
                            offer_ids[(offer_code, "2026-v1")]
                            if offer_code
                            else None
                        ),
                        **values,
                    )
                )

        # 5. Agent slots for the next 14 days. Availability is derived from callbacks,
        # so there is no mutable "free/taken" flag here.
        today = date.today()
        for offset in range(DAYS_AHEAD):
            day = today + timedelta(days=offset)
            for agent in AGENTS:
                for hour in agent["hours"]:
                    starts_at = datetime(
                        day.year, day.month, day.day, hour, 0, tzinfo=UTC
                    )
                    slot_id = seed_id(
                        "agent-slot", f"{agent['agent_ref']}:{starts_at.isoformat()}"
                    )
                    if await session.get(AgentSlot, slot_id) is None:
                        session.add(
                            AgentSlot(
                                id=slot_id,
                                agent_ref=agent["agent_ref"],
                                agent_name=agent["agent_name"],
                                languages=agent["languages"],
                                skills=agent["skills"],
                                timezone=agent["timezone"],
                                starts_at=starts_at,
                                ends_at=starts_at + timedelta(hours=1),
                                delivery_channel="phone",
                            )
                        )

        await session.commit()

        counts = {}
        for name, model in (
            ("customers", Customer),
            ("bills", Bill),
            ("bill lines", BillLine),
            ("offers", Offer),
            ("agent slots", AgentSlot),
        ):
            counts[name] = await session.scalar(select(func.count()).select_from(model))

    await engine.dispose()
    print(
        "Database ready: "
        + ", ".join(f"{count} {name}" for name, count in counts.items())
        + "."
    )


if __name__ == "__main__":
    asyncio.run(main())
