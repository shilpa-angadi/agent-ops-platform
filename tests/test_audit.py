import json
from pathlib import Path

from agentops.audit import AuditLog


def fill(path: Path, n: int = 5) -> AuditLog:
    log = AuditLog(path)
    for i in range(n):
        log.append("event", "tester", "run1", {"i": i})
    return log


def test_chain_verifies(tmp_path: Path) -> None:
    log = fill(tmp_path / "a.jsonl")
    assert log.verify().ok
    assert log.verify().records == 5


def test_edit_detected(tmp_path: Path) -> None:
    log = fill(tmp_path / "a.jsonl")
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["payload"]["i"] = 99
    lines[2] = json.dumps(rec)
    log.path.write_text("\n".join(lines) + "\n")
    result = log.verify()
    assert not result.ok
    assert result.first_bad_seq == 3


def test_deletion_detected(tmp_path: Path) -> None:
    log = fill(tmp_path / "a.jsonl")
    lines = log.path.read_text().splitlines()
    del lines[1]
    log.path.write_text("\n".join(lines) + "\n")
    assert log.verify().first_bad_seq == 2


def test_records_filter_by_run(tmp_path: Path) -> None:
    log = fill(tmp_path / "a.jsonl", 2)
    log.append("event", "tester", "run2", {})
    assert len(log.records("run2")) == 1
    assert len(log.records()) == 3
