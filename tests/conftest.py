from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from agentops import agents
from agentops.audit import AuditLog
from agentops.config import Settings
from agentops.context_graph import ContextGraph
from agentops.db import init_db, make_engine
from agentops.engine import AgentOps, Runtime
from agentops.tracing import MemorySink, Tracer

TODAY = date(2026, 6, 1)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path}/ops.db",
        checkpoint_path=tmp_path / "checkpoints.db",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "traces.jsonl",
    )


@pytest.fixture
def sink() -> MemorySink:
    return MemorySink()


@pytest.fixture
def runtime(settings: Settings, sink: MemorySink) -> Runtime:
    engine = make_engine(settings.database_url)
    return Runtime(
        llm=agents.offline_llm(),
        sessions=init_db(engine, today=date.today()),
        policy=ContextGraph.from_file(settings.policy_path),
        audit=AuditLog(settings.audit_path),
        tracer=Tracer(sink),
    )


@pytest.fixture
def ops(runtime: Runtime) -> AgentOps:
    return AgentOps.in_memory(runtime)
