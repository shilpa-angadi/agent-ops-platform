"""HTTP API and a small approvals console."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select

from agentops.config import get_settings
from agentops.db import Run
from agentops.engine import AgentOps

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class RunRequest(BaseModel):
    request: str = Field(min_length=3, max_length=2000)


class ApprovalRequest(BaseModel):
    approved: bool
    approver: str = Field(min_length=1, max_length=100)
    note: str = ""


def get_ops(request: Request) -> AgentOps:
    if request.app.state.ops is None:
        request.app.state.ops = AgentOps.from_settings(get_settings())
    ops: AgentOps = request.app.state.ops
    return ops


Ops = Annotated[AgentOps, Depends(get_ops)]


def create_app(ops: AgentOps | None = None) -> FastAPI:
    app = FastAPI(title="agent-ops-platform", version="0.1.0")
    app.state.ops = ops

    def run_view(ops: AgentOps, run_id: str) -> dict[str, Any]:
        try:
            state = ops.state(run_id)
        except KeyError as exc:
            raise HTTPException(404, f"run {run_id} not found") from exc
        return {**state, "pending": ops.pending(run_id)}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/runs", status_code=201)
    def start_run(body: RunRequest, ops: Ops) -> dict[str, Any]:
        state = ops.start(body.request, actor="api")
        return run_view(ops, state["run_id"])

    @app.get("/api/runs")
    def list_runs(ops: Ops) -> list[dict[str, Any]]:
        with ops.rt.sessions() as session:
            runs = session.scalars(select(Run).order_by(Run.created_at.desc()).limit(100)).all()
            return [
                {"id": r.id, "request": r.request, "status": r.status, "summary": r.summary, "created_at": r.created_at}
                for r in runs
            ]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, ops: Ops) -> dict[str, Any]:
        return run_view(ops, run_id)

    @app.post("/api/runs/{run_id}/approval")
    def approve(run_id: str, body: ApprovalRequest, ops: Ops) -> dict[str, Any]:
        try:
            ops.resume(run_id, body.approved, body.approver, body.note)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return run_view(ops, run_id)

    @app.get("/api/audit")
    def audit(ops: Ops, run_id: str | None = None) -> list[dict[str, Any]]:
        return ops.rt.audit.records(run_id)

    @app.get("/api/audit/verify")
    def verify(ops: Ops) -> dict[str, Any]:
        return ops.rt.audit.verify().__dict__

    # ------------------------------------------------------------------ console

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, ops: Ops) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request, "index.html", {"runs": list_runs(ops)})

    @app.post("/runs")
    def submit(request: Annotated[str, Form()], ops: Ops) -> RedirectResponse:
        state = ops.start(request, actor="console")
        return RedirectResponse(f"/runs/{state['run_id']}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str, ops: Ops) -> HTMLResponse:
        context = {"run": run_view(ops, run_id), "audit": ops.rt.audit.records(run_id)}
        return TEMPLATES.TemplateResponse(request, "run.html", context)

    @app.post("/runs/{run_id}/approval")
    def decide(
        run_id: str,
        decision: Annotated[str, Form()],
        approver: Annotated[str, Form()],
        ops: Ops,
        note: Annotated[str, Form()] = "",
    ) -> RedirectResponse:
        try:
            ops.resume(run_id, decision == "approve", approver, note)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    return app


app = create_app()
