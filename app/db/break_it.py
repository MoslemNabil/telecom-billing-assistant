# app/db/break_it.py
"""Try to put bad callbacks into the database and see what it says.

    uv run python -m app.db.break_it

Run ``app.db.setup`` first: this uses the first seeded customer and two agent slots.
"""
import asyncio
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db.database import make_engine, make_sessions
from app.db.models import AgentSlot, Callback, Customer

ATTEMPTS = [
    ("1. A normal callback for slot 1", {"reference": "CBK-TEST01", "slot": 0, "idempotency_key": "test-key-1"}),
    ("2. Someone else books slot 1", {"reference": "CBK-TEST02", "slot": 0, "idempotency_key": "test-key-2"}),
    ("3. A callback for an unknown slot", {"reference": "CBK-TEST03", "slot": None, "idempotency_key": "test-key-3"}),
    ("4. A status of 'maybe'",
     {"reference": "CBK-TEST04", "slot": 1, "status": "maybe", "idempotency_key": "test-key-4"}),
]


def short(error: IntegrityError) -> str:
    """The database's own message, first line only."""
    message = str(error.orig).splitlines()[0]
    return message.split(">: ", 1)[-1]  # PostgreSQL's message starts with "<class '...'>: "


async def main() -> None:
    engine = make_engine(get_settings().DATABASE_URL)
    sessions = make_sessions(engine)

    async with sessions() as session:
        customer_id = await session.scalar(
            select(Customer.id).order_by(Customer.external_id).limit(1)
        )
        slot_ids = list(
            await session.scalars(
                select(AgentSlot.id).order_by(AgentSlot.starts_at).limit(2)
            )
        )
        if customer_id is None or len(slot_ids) < 2:
            raise SystemExit("Run `uv run python -m app.db.setup` first.")

        # Start clean: remove this script's test callbacks from an earlier run.
        await session.execute(
            delete(Callback).where(Callback.reference.like("CBK-TEST%"))
        )
        await session.commit()

    for label, values in ATTEMPTS:
        async with sessions() as session:
            data = dict(values)
            slot = data.pop("slot")
            slot_id = slot_ids[slot] if slot is not None else uuid.uuid4()
            session.add(
                Callback(
                    **data,
                    customer_id=customer_id,
                    agent_slot_id=slot_id,
                    language="en",
                )
            )
            try:
                await session.commit()
                print(f"{label:<38} accepted")
            except IntegrityError as error:
                print(f"{label:<38} REFUSED: {short(error)}")

    async with sessions() as session:  # 5. Cancel callback 1: now slot 1 can be booked again.
        first = update(Callback).where(Callback.reference == "CBK-TEST01")
        await session.execute(first.values(status="cancelled"))
        session.add(
            Callback(
                reference="CBK-TEST05",
                customer_id=customer_id,
                agent_slot_id=slot_ids[0],
                language="en",
                idempotency_key="test-key-5",
            )
        )
        await session.commit()
        print(f"{'5. Cancel 1, then book slot 1':<38} accepted")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
