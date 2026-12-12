"""The LangGraph workflow: guard -> planner -> worker (loop, with approval interrupts) -> reviewer."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy.orm import Session, sessionmaker

from agentops import agents
from agentops.audit import AuditLog
from agentops.config import Settings
from agentops.context_graph import ContextGraph, Effect
from agentops.db import Run, init_db, make_engine
from agentops.guardrails import redact, score_injection
from agentops.llm import LLM, LLMError, MockLLM, build_llm
from agentops.tools import TOOLS, ToolError
from agentops.tracing import JsonlSink, LangfuseSink, Sink, Tracer

RunStatus = Literal["running", "awaiting_approval", "completed", "incomplete", "blocked", "failed"]


class StepResult(TypedDict, total=False):
    index: int
    tool: str
    args: dict[str, Any]
    status: str  # done | denied | rejected | error
    output: dict[str, Any] | None
    error: str
    decision: dict[str, Any]
    approver: str


class RunState(TypedDict, total=False):
    run_id: str
    request: str
    status: RunStatus
    plan: list[dict[str, Any]]
    cursor: int
    results: list[StepResult]
    review: dict[str, Any]
    error: str


@dataclass
class Runtime:
    llm: LLM
    sessions: sessionmaker[Session]
    policy: ContextGraph
    audit: AuditLog
    tracer: Tracer


def _audit(rt: Runtime, state: RunState, event: str, payload: dict[str, Any], actor: str = "agent") -> None:
    rt.audit.append(event, actor, state["run_id"], payload)


def build_graph(rt: Runtime, checkpointer: BaseCheckpointSaver[Any]) -> Any:
    def guard(state: RunState) -> dict[str, Any]:
        with rt.tracer.span(state["run_id"], "guard_input", "guardrail", state["request"]) as span:
            result = score_injection(state["request"])
            span.output = {"score": result.score, "signals": result.signals}
        if result.flagged:
            _audit(rt, state, "input_blocked", {"score": result.score, "signals": list(result.signals)})
            return {"status": "blocked", "error": f"prompt injection suspected ({', '.join(result.signals)})"}
        return {"status": "running"}

    def planner(state: RunState) -> dict[str, Any]:
        with rt.tracer.span(state["run_id"], "planner", "agent", state["request"]) as span:
            try:
                plan, completion = agents.make_plan(rt.llm, state["request"])
            except LLMError as exc:
                _audit(rt, state, "plan_failed", {"error": str(exc)})
                return {"status": "failed", "error": str(exc)}
            steps = [s.model_dump() for s in plan.steps]
            span.output = steps
            span.metadata = {"model": completion.model, "usage": completion.usage.__dict__}
        _audit(rt, state, "plan_created", {"steps": steps})
        return {"plan": steps, "cursor": 0, "results": []}

    def worker(state: RunState) -> dict[str, Any]:
        idx = state["cursor"]
        step = state["plan"][idx]
        tool = TOOLS[step["tool"]]
        outputs = [r.get("output") for r in state["results"]]
        result: StepResult = {"index": idx, "tool": tool.name}
        with rt.tracer.span(state["run_id"], f"tool:{tool.name}", "tool", step["args"]) as span:
            try:
                args = agents.resolve_refs(step["args"], outputs)
                result["args"] = args
                params = tool.parse(args)
                with rt.sessions() as session:
                    if tool.kind == "write":
                        assert tool.policy_context is not None
                        decision = rt.policy.decide(tool.name, tool.policy_context(session, params))
                        result["decision"] = {
                            "effect": decision.effect.label(),
                            "path": decision.path,
                            "reasons": decision.reasons,
                        }
                        if decision.effect is Effect.DENY:
                            result["status"] = "denied"
                            result["output"] = None
                            _audit(rt, state, "policy_denied", {"step": idx, "tool": tool.name, "path": decision.path})
                            span.output = result
                            return _advance(state, result)
                        if decision.effect is Effect.REQUIRE_APPROVAL:
                            answer = interrupt(
                                {
                                    "step": idx,
                                    "tool": tool.name,
                                    "args": {k: redact(str(v)) for k, v in args.items()},
                                    "why": step.get("why", ""),
                                    "policy": decision.explain(),
                                    "reasons": decision.reasons,
                                }
                            )
                            approver = str(answer.get("approver", "unknown"))
                            result["approver"] = approver
                            if not answer.get("approved"):
                                result["status"] = "rejected"
                                result["output"] = None
                                _audit(
                                    rt,
                                    state,
                                    "approval_denied",
                                    {"step": idx, "note": answer.get("note", "")},
                                    approver,
                                )
                                span.output = result
                                return _advance(state, result)
                            _audit(
                                rt, state, "approval_granted", {"step": idx, "note": answer.get("note", "")}, approver
                            )
                        else:
                            _audit(rt, state, "policy_allowed", {"step": idx, "tool": tool.name, "path": decision.path})
                    output = tool.fn(session, params)
                    session.commit()
                result["status"] = "done"
                result["output"] = output
                _audit(rt, state, "tool_executed", {"step": idx, "tool": tool.name, "output": output})
            except (ToolError, LLMError) as exc:
                result["status"] = "error"
                result["output"] = None
                result["error"] = str(exc)
                _audit(rt, state, "tool_failed", {"step": idx, "tool": tool.name, "error": str(exc)})
            span.output = result
        return _advance(state, result)

    def reviewer(state: RunState) -> dict[str, Any]:
        with rt.tracer.span(state["run_id"], "reviewer", "agent") as span:
            try:
                verdict, _ = agents.review(
                    rt.llm, state["request"], state.get("plan", []), [dict(r) for r in state.get("results", [])]
                )
            except LLMError as exc:
                return {"status": "failed", "error": str(exc)}
            span.output = verdict.model_dump()
        _audit(rt, state, "review_completed", verdict.model_dump(), "reviewer")
        status: RunStatus = "completed" if verdict.verdict == "complete" else "incomplete"
        return {"review": verdict.model_dump(), "status": status}

    def after_guard(state: RunState) -> str:
        return END if state["status"] == "blocked" else "planner"

    def after_planner(state: RunState) -> str:
        if state.get("status") == "failed":
            return END
        return "worker" if state["plan"] else "reviewer"

    def after_worker(state: RunState) -> str:
        return "worker" if state["cursor"] < len(state["plan"]) else "reviewer"

    g = StateGraph(RunState)
    g.add_node("guard", guard)
    g.add_node("planner", planner)
    g.add_node("worker", worker)
    g.add_node("reviewer", reviewer)
    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", after_guard, ["planner", END])
    g.add_conditional_edges("planner", after_planner, ["worker", "reviewer", END])
    g.add_conditional_edges("worker", after_worker, ["worker", "reviewer"])
    g.add_edge("reviewer", END)
    return g.compile(checkpointer=checkpointer)


def _advance(state: RunState, result: StepResult) -> dict[str, Any]:
    return {"results": [*state["results"], result], "cursor": state["cursor"] + 1}


class AgentOps:
    """Facade used by the API and CLI: start runs, resume them after approval, read state."""

    def __init__(self, rt: Runtime, checkpointer: BaseCheckpointSaver[Any]) -> None:
        self.rt = rt
        self.graph = build_graph(rt, checkpointer)

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentOps:
        settings.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        if settings.database_url.startswith("sqlite:///"):
            Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        llm = build_llm(settings)
        if isinstance(llm, MockLLM):
            llm = agents.offline_llm()
        sinks: list[Sink] = [JsonlSink(settings.trace_path)]
        if settings.langfuse_host and settings.langfuse_public_key:
            sinks.append(
                LangfuseSink(settings.langfuse_host, settings.langfuse_public_key, settings.langfuse_secret_key)
            )
        rt = Runtime(
            llm=llm,
            sessions=init_db(make_engine(settings.database_url)),
            policy=ContextGraph.from_file(settings.policy_path),
            audit=AuditLog(settings.audit_path),
            tracer=Tracer(*sinks),
        )
        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(settings.checkpoint_path, check_same_thread=False)
        return cls(rt, SqliteSaver(conn))

    @staticmethod
    def in_memory(rt: Runtime) -> AgentOps:
        return AgentOps(rt, InMemorySaver())

    def _config(self, run_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": run_id}}

    def _sync(self, run_id: str, raw: dict[str, Any]) -> RunState:
        state = self.state(run_id)
        with self.rt.sessions() as session:
            run = session.get(Run, run_id)
            if run is not None:
                run.status = state["status"]
                run.summary = state.get("review", {}).get("summary", state.get("error", ""))
                run.updated_at = datetime.now(UTC)
                session.commit()
        return state

    def start(self, request: str, actor: str = "user") -> RunState:
        run_id = uuid.uuid4().hex[:12]
        with self.rt.sessions() as session:
            session.add(Run(id=run_id, request=request, status="running"))
            session.commit()
        self.rt.audit.append("run_started", actor, run_id, {"request": request})
        raw = self.graph.invoke({"run_id": run_id, "request": request}, self._config(run_id))
        return self._sync(run_id, raw)

    def resume(self, run_id: str, approved: bool, approver: str, note: str = "") -> RunState:
        if self.pending(run_id) is None:
            raise ValueError(f"run {run_id} is not waiting for approval")
        raw = self.graph.invoke(
            Command(resume={"approved": approved, "approver": approver, "note": note}),
            self._config(run_id),
        )
        return self._sync(run_id, raw)

    def pending(self, run_id: str) -> dict[str, Any] | None:
        snapshot = self.graph.get_state(self._config(run_id))
        for task in snapshot.tasks:
            for intr in task.interrupts:
                value: dict[str, Any] = intr.value
                return value
        return None

    def state(self, run_id: str) -> RunState:
        snapshot = self.graph.get_state(self._config(run_id))
        values: RunState = dict(snapshot.values)  # type: ignore[assignment]
        if not values:
            raise KeyError(run_id)
        if self.pending(run_id) is not None:
            values["status"] = "awaiting_approval"
        return values
