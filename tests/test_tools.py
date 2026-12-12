from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from agentops.db import OutboxEmail, init_db, make_engine
from agentops.tools import TOOLS, ToolError, email_ctx, refund_ctx
from agentops.tracing import JsonlSink, MemorySink, Tracer


@pytest.fixture
def sessions(tmp_path: Path) -> sessionmaker[Session]:
    return init_db(make_engine(f"sqlite:///{tmp_path}/t.db"), today=date(2026, 6, 1))


def call(sessions: sessionmaker[Session], name: str, **args: object) -> dict:
    tool = TOOLS[name]
    with sessions() as s:
        out = tool.fn(s, tool.parse(args))
        s.commit()
        return out


def test_refund_cannot_exceed_balance(sessions: sessionmaker[Session]) -> None:
    call(sessions, "issue_refund", order_id=1042, amount="60", reason="damaged")
    with pytest.raises(ToolError, match="exceeds refundable balance"):
        call(sessions, "issue_refund", order_id=1042, amount="30", reason="again")


def test_bad_args_are_tool_errors() -> None:
    with pytest.raises(ToolError, match="bad arguments"):
        TOOLS["issue_refund"].parse({"order_id": 1042, "amount": -5, "reason": "x"})


def test_unknown_order(sessions: sessionmaker[Session]) -> None:
    with pytest.raises(ToolError, match="not found"):
        call(sessions, "get_order", order_id=1)


def test_refund_policy_context(sessions: sessionmaker[Session]) -> None:
    with sessions() as s:
        ctx = refund_ctx(s, TOOLS["issue_refund"].parse({"order_id": 1048, "amount": "10", "reason": "defect"}))
    assert ctx["order"]["defect"] is True
    assert ctx["order"]["days_since_delivery"] is not None
    assert ctx["customer"]["tier"] == "standard"


def test_email_context_flags_pii(sessions: sessionmaker[Session]) -> None:
    with sessions() as s:
        p = TOOLS["send_email"].parse({"customer_id": 1, "subject": "hi", "body": "card 4111 1111 1111 1111"})
        assert email_ctx(s, p) == {"contains_pii": True}


def test_email_goes_to_outbox(sessions: sessionmaker[Session]) -> None:
    out = call(sessions, "send_email", customer_id=1, subject="Update", body="Done.")
    with sessions() as s:
        mail = s.get(OutboxEmail, out["outbox_id"])
        assert mail is not None and mail.to == "asha@kulkarni-traders.in"


def test_days_since_delivery(sessions: sessionmaker[Session]) -> None:
    out = call(sessions, "get_order", order_id=1050)
    assert out["days_since_delivery"] is None
    assert Decimal(str(call(sessions, "get_order", order_id=1045)["total"])) == Decimal("2400")


def test_tracer_records_errors(tmp_path: Path) -> None:
    mem = MemorySink()
    tracer = Tracer(mem, JsonlSink(tmp_path / "t.jsonl"))
    with pytest.raises(RuntimeError), tracer.span("t1", "boom"):
        raise RuntimeError("bad")
    assert mem.spans[0].error == "RuntimeError: bad"
    assert "boom" in (tmp_path / "t.jsonl").read_text()
