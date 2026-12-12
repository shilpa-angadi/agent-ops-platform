"""Command line: run requests, approve them, verify the audit log, serve the API or MCP server."""

from __future__ import annotations

import json

import typer
import uvicorn

from agentops.config import get_settings
from agentops.engine import AgentOps

app = typer.Typer(help="Agent Ops: planner, worker and reviewer agents with approvals.", no_args_is_help=True)


def _ops() -> AgentOps:
    return AgentOps.from_settings(get_settings())


def _show(state: dict[str, object]) -> None:
    typer.echo(json.dumps(state, indent=2, default=str))


@app.command()
def run(request: str) -> None:
    """Start a run for REQUEST."""
    ops = _ops()
    state = ops.start(request, actor="cli")
    _show({**state, "pending": ops.pending(state["run_id"])})


@app.command()
def approve(run_id: str, approver: str, reject: bool = False, note: str = "") -> None:
    """Approve (or --reject) the step a run is waiting on."""
    _show(dict(_ops().resume(run_id, not reject, approver, note)))


@app.command()
def verify() -> None:
    """Check the audit log hash chain."""
    result = _ops().rt.audit.verify()
    typer.echo(json.dumps(result.__dict__))
    raise typer.Exit(0 if result.ok else 1)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Serve the API and approvals console."""
    uvicorn.run("agentops.api:app", host=host, port=port)


@app.command()
def mcp() -> None:
    """Run the MCP data server on stdio."""
    from agentops.mcp_server import main

    main()


if __name__ == "__main__":
    get_settings()
    app()
