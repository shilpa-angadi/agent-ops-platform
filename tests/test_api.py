from fastapi.testclient import TestClient

from agentops.api import create_app
from agentops.engine import AgentOps


def client(ops: AgentOps) -> TestClient:
    return TestClient(create_app(ops))


def test_run_and_approve_over_api(ops: AgentOps) -> None:
    c = client(ops)
    run = c.post("/api/runs", json={"request": "Refund 150 on order 1043"}).json()
    assert run["status"] == "awaiting_approval"
    assert run["pending"]["tool"] == "issue_refund"

    done = c.post(f"/api/runs/{run['run_id']}/approval", json={"approved": True, "approver": "maya"}).json()
    assert done["status"] == "completed"
    assert c.get("/api/audit/verify").json()["ok"] is True


def test_double_approval_conflicts(ops: AgentOps) -> None:
    c = client(ops)
    run = c.post("/api/runs", json={"request": "Refund 150 on order 1043"}).json()
    c.post(f"/api/runs/{run['run_id']}/approval", json={"approved": True, "approver": "maya"})
    again = c.post(f"/api/runs/{run['run_id']}/approval", json={"approved": True, "approver": "maya"})
    assert again.status_code == 409


def test_unknown_run_404(ops: AgentOps) -> None:
    assert client(ops).get("/api/runs/nope").status_code == 404


def test_console_flow(ops: AgentOps) -> None:
    c = client(ops)
    resp = c.post("/runs", data={"request": "Refund 150 on order 1043"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "Approval needed: issue_refund" in resp.text
    run_id = resp.url.path.rsplit("/", 1)[-1]
    resp = c.post(f"/runs/{run_id}/approval", data={"decision": "approve", "approver": "maya"}, follow_redirects=True)
    assert "completed" in resp.text
    assert "approval granted" in resp.text
    assert run_id in c.get("/").text


def test_validation(ops: AgentOps) -> None:
    assert client(ops).post("/api/runs", json={"request": ""}).status_code == 422
