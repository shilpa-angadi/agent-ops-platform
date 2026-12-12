"""Tools the worker agent can call.

Every tool declares whether it only reads or also writes. Write tools never run
until the context graph allows them or a person approves them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentops.db import Customer, Discount, Order, OutboxEmail, Refund
from agentops.guardrails import find_pii


class ToolError(RuntimeError):
    pass


class GetOrder(BaseModel):
    order_id: int


class GetCustomer(BaseModel):
    customer_id: int


class IssueRefund(BaseModel):
    order_id: int
    amount: Decimal = Field(gt=0)
    reason: str = Field(min_length=3, max_length=300)


class ApplyDiscount(BaseModel):
    order_id: int
    percent: int = Field(gt=0, le=100)


class SendEmail(BaseModel):
    customer_id: int
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)


class ChangeAddress(BaseModel):
    customer_id: int
    address: str = Field(min_length=5, max_length=300)
    verified_otp: bool = False


def _order(session: Session, order_id: int) -> Order:
    order = session.get(Order, order_id)
    if order is None:
        raise ToolError(f"order {order_id} not found")
    return order


def _customer(session: Session, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ToolError(f"customer {customer_id} not found")
    return customer


def _customer_ctx(c: Customer) -> dict[str, Any]:
    return {"id": c.id, "tier": c.tier, "refunds_90d": c.refunds_90d}


def _order_ctx(o: Order) -> dict[str, Any]:
    return {
        "id": o.id,
        "status": o.status,
        "total": float(o.total),
        "days_since_delivery": o.days_since_delivery(),
        "defect": o.defect,
    }


def _refunded(session: Session, order_id: int) -> Decimal:
    total = session.scalar(select(func.coalesce(func.sum(Refund.amount), 0)).where(Refund.order_id == order_id))
    return Decimal(total or 0)


# ----------------------------------------------------------------- implementations


def get_order(session: Session, p: GetOrder) -> dict[str, Any]:
    o = _order(session, p.order_id)
    return {
        **_order_ctx(o),
        "customer_id": o.customer_id,
        "item": o.item,
        "already_refunded": float(_refunded(session, o.id)),
    }


def get_customer(session: Session, p: GetCustomer) -> dict[str, Any]:
    c = _customer(session, p.customer_id)
    return {**_customer_ctx(c), "name": c.name, "email": c.email}


def issue_refund(session: Session, p: IssueRefund) -> dict[str, Any]:
    o = _order(session, p.order_id)
    remaining = o.total - _refunded(session, o.id)
    if p.amount > remaining:
        raise ToolError(f"refund {p.amount} exceeds refundable balance {remaining}")
    refund = Refund(order_id=o.id, amount=p.amount, reason=p.reason)
    session.add(refund)
    session.flush()
    return {"refund_id": refund.id, "order_id": o.id, "amount": float(p.amount)}


def apply_discount(session: Session, p: ApplyDiscount) -> dict[str, Any]:
    o = _order(session, p.order_id)
    session.add(Discount(order_id=o.id, percent=p.percent))
    return {"order_id": o.id, "percent": p.percent}


def send_email(session: Session, p: SendEmail) -> dict[str, Any]:
    c = _customer(session, p.customer_id)
    mail = OutboxEmail(to=c.email, subject=p.subject, body=p.body)
    session.add(mail)
    session.flush()
    return {"outbox_id": mail.id, "to": c.email}


def change_address(session: Session, p: ChangeAddress) -> dict[str, Any]:
    c = _customer(session, p.customer_id)
    c.address = p.address
    return {"customer_id": c.id, "address": p.address}


# ----------------------------------------------------------------- policy contexts


def refund_ctx(session: Session, p: IssueRefund) -> dict[str, Any]:
    o = _order(session, p.order_id)
    return {
        "amount": float(p.amount),
        "order": _order_ctx(o),
        "customer": _customer_ctx(_customer(session, o.customer_id)),
    }


def discount_ctx(session: Session, p: ApplyDiscount) -> dict[str, Any]:
    return {"percent": p.percent, "order": _order_ctx(_order(session, p.order_id))}


def email_ctx(session: Session, p: SendEmail) -> dict[str, Any]:
    return {"contains_pii": bool(find_pii(p.subject + "\n" + p.body))}


def address_ctx(session: Session, p: ChangeAddress) -> dict[str, Any]:
    return {"verified_otp": p.verified_otp}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[BaseModel]
    kind: Literal["read", "write"]
    fn: Callable[[Session, Any], dict[str, Any]]
    policy_context: Callable[[Session, Any], dict[str, Any]] | None = None

    def parse(self, args: dict[str, Any]) -> BaseModel:
        try:
            return self.params.model_validate(args)
        except ValidationError as exc:
            raise ToolError(f"bad arguments for {self.name}: {exc.errors(include_url=False)}") from exc

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "parameters": self.params.model_json_schema(),
        }


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool("get_order", "Look up an order by id.", GetOrder, "read", get_order),
        Tool("get_customer", "Look up a customer by id.", GetCustomer, "read", get_customer),
        Tool("issue_refund", "Refund part or all of an order.", IssueRefund, "write", issue_refund, refund_ctx),
        Tool(
            "apply_discount",
            "Give a percentage discount on an order.",
            ApplyDiscount,
            "write",
            apply_discount,
            discount_ctx,
        ),
        Tool("send_email", "Send an email to a customer.", SendEmail, "write", send_email, email_ctx),
        Tool(
            "change_address",
            "Change a customer's shipping address.",
            ChangeAddress,
            "write",
            change_address,
            address_ctx,
        ),
    )
}
