"""Demo operations database: customers, orders, refunds and an email outbox.

Runs on SQLite by default and on PostgreSQL in Docker Compose and CI.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String, create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200))
    tier: Mapped[str] = mapped_column(String(20), default="standard")
    refunds_90d: Mapped[int] = mapped_column(default=0)
    address: Mapped[str] = mapped_column(String(300), default="")


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    item: Mapped[str] = mapped_column(String(120))
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    status: Mapped[str] = mapped_column(String(20))
    delivered_on: Mapped[date | None]
    defect: Mapped[bool] = mapped_column(default=False)

    def days_since_delivery(self, today: date | None = None) -> int | None:
        if self.delivered_on is None:
            return None
        return ((today or date.today()) - self.delivered_on).days


class Refund(Base):
    __tablename__ = "refunds"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    reason: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))


class Discount(Base):
    __tablename__ = "discounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    percent: Mapped[int]


class OutboxEmail(Base):
    __tablename__ = "outbox"
    id: Mapped[int] = mapped_column(primary_key=True)
    to: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(4000))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))


CUSTOMERS = [
    (1, "Asha Kulkarni", "asha@kulkarni-traders.in", "standard", 0, "12 MG Road, Pune"),
    (2, "Northwind Foods", "ops@northwindfoods.example", "enterprise", 1, "Plant 4, Leeds"),
    (3, "Ravi Menon", "ravi.menon@example.com", "standard", 3, "8 Lake View, Kochi"),
    (4, "Blue Harbor Retail", "ap@blueharbor.example", "enterprise", 4, "Pier 9, Seattle"),
    (5, "Meera Joshi", "meera.j@example.org", "standard", 0, "44 Residency Rd, Bengaluru"),
    (6, "Tomás Alvarez", "tomas@alvarez.example", "standard", 1, "Calle 5, Valencia"),
]

# (id, customer, item, total, status, days since delivery or None, defect)
ORDERS = [
    (1042, 1, "Espresso machine", "89.00", "delivered", 6, False),
    (1043, 1, "Grinder", "249.00", "delivered", 12, False),
    (1044, 2, "Cold-chain sensors x40", "860.00", "delivered", 9, False),
    (1045, 2, "Pallet scanner", "2400.00", "delivered", 3, False),
    (1046, 3, "Desk lamp", "35.00", "delivered", 4, False),
    (1047, 4, "POS terminals x6", "780.00", "delivered", 20, False),
    (1048, 5, "Air purifier", "310.00", "delivered", 48, True),
    (1049, 5, "Filter pack", "45.00", "delivered", 50, False),
    (1050, 6, "Road bike helmet", "120.00", "shipped", None, False),
    (1051, 6, "Bike lights", "60.00", "processing", None, False),
]


def make_engine(url: str) -> Engine:
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, connect_args=connect_args)


def init_db(engine: Engine, today: date | None = None) -> sessionmaker[Session]:
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as session:
        if session.scalar(select(Customer).limit(1)) is None:
            seed(session, today or date.today())
            session.commit()
    return factory


def seed(session: Session, today: date) -> None:
    for cid, name, email, tier, refunds, address in CUSTOMERS:
        session.add(Customer(id=cid, name=name, email=email, tier=tier, refunds_90d=refunds, address=address))
    for oid, cid, item, total, status, days, defect in ORDERS:
        delivered = today - timedelta(days=days) if days is not None else None
        session.add(
            Order(
                id=oid,
                customer_id=cid,
                item=item,
                total=Decimal(total),
                status=status,
                delivered_on=delivered,
                defect=defect,
            )
        )


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    request: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(30))
    summary: Mapped[str] = mapped_column(String(2000), default="")
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))
