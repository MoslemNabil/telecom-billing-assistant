# examples/first_model.py
"""The same customers table with SQLAlchemy: a Python class instead of SQL strings.

    uv run python examples/first_model.py

echo=True prints every SQL statement SQLAlchemy writes for us. The example database is in memory.
"""
import asyncio

from sqlalchemy import CheckConstraint, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """The parent of every table class."""


class Customer(Base):
    """One class = one table. One object = one row."""

    __tablename__ = "customers"
    __table_args__ = (CheckConstraint("monthly_fee_egp > 0", name="positive_fee"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str]
    plan_code: Mapped[str]
    monthly_fee_egp: Mapped[int]


async def main() -> None:
    engine = create_async_engine("sqlite+aiosqlite://", echo=True)

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    sessions = async_sessionmaker(engine)
    async with sessions() as session:
        session.add(Customer(id=1, full_name="Nora Ahmed", plan_code="FIBER-200", monthly_fee_egp=500))
        session.add(Customer(id=2, full_name="Karim Hassan", plan_code="FIBER-500", monthly_fee_egp=600))
        await session.commit()

        for customer in await session.scalars(select(Customer)):
            print(customer.full_name, customer.plan_code, customer.monthly_fee_egp)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
