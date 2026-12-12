"""Runs against a real PostgreSQL when AGENTOPS_TEST_PG_URL is set (CI provides one)."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from agentops import agents
from agentops.audit import AuditLog
from agentops.config import Settings
from agentops.context_graph import ContextGraph
from agentops.db import Base, init_db
from agentops.engine import AgentOps, Runtime
from agentops.mcp_server import run_query
from agentops.tracing import MemorySink, Tracer

PG_URL = os.environ.get("AGENTOPS_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="AGENTOPS_TEST_PG_URL not set")


@pytest.fixture
def pg_engine():  # type: ignore[no-untyped-def]
    assert PG_URL
    schema = f"t_{uuid.uuid4().hex[:8]}"
    admin = create_engine(PG_URL)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(PG_URL, connect_args={"options": f"-csearch_path={schema}"})
    yield engine
    Base.metadata.drop_all(engine)
    with admin.begin() as conn:
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))


def test_read_only_transaction_blocks_side_effects(pg_engine) -> None:  # type: ignore[no-untyped-def]
    init_db(pg_engine)
    assert run_query(pg_engine, "SELECT count(*) FROM orders")["rows"] == [[10]]
    with pytest.raises(DBAPIError, match="read-only"):
        run_query(pg_engine, "SELECT nextval(pg_get_serial_sequence('refunds', 'id'))")


def test_full_run_on_postgres(pg_engine, tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = Settings(audit_path=tmp_path / "audit.jsonl")
    rt = Runtime(
        llm=agents.offline_llm(),
        sessions=init_db(pg_engine),
        policy=ContextGraph.from_file(settings.policy_path),
        audit=AuditLog(settings.audit_path),
        tracer=Tracer(MemorySink()),
    )
    ops = AgentOps.in_memory(rt)
    run = ops.start("Refund 150 on order 1043")
    done = ops.resume(run["run_id"], True, "maya")
    assert done["status"] == "completed"
    assert done["results"][1]["output"]["amount"] == 150.0
