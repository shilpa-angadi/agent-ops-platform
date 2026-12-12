"""Append-only, hash-chained audit log.

Each record stores the hash of the record before it, so editing, deleting or
reordering any line breaks the chain and ``verify`` points at the first bad entry.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _digest(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    records: int
    first_bad_seq: int | None = None
    reason: str = ""


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _tail(self) -> tuple[int, str]:
        if not self.path.exists():
            return 0, GENESIS
        last = None
        with self.path.open() as fh:
            for line in fh:
                if line.strip():
                    last = line
        if last is None:
            return 0, GENESIS
        rec = json.loads(last)
        return int(rec["seq"]), str(rec["hash"])

    def append(self, event: str, actor: str, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            seq, prev = self._tail()
            record: dict[str, Any] = {
                "seq": seq + 1,
                "ts": datetime.now(UTC).isoformat(),
                "event": event,
                "actor": actor,
                "run_id": run_id,
                "payload": payload,
                "prev_hash": prev,
            }
            record["hash"] = _digest(record)
            with self.path.open("a") as fh:
                fh.write(json.dumps(record, default=str) + "\n")
            return record

    def records(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
        return [r for r in out if run_id is None or r["run_id"] == run_id]

    def verify(self) -> VerifyResult:
        prev, expected_seq = GENESIS, 1
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        for line in lines:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                return VerifyResult(False, expected_seq - 1, expected_seq, "unparseable line")
            seq = rec.get("seq")
            if seq != expected_seq:
                return VerifyResult(False, expected_seq - 1, expected_seq, f"expected seq {expected_seq}, got {seq}")
            if rec.get("prev_hash") != prev:
                return VerifyResult(False, expected_seq - 1, seq, "chain broken (prev_hash mismatch)")
            if rec.get("hash") != _digest(rec):
                return VerifyResult(False, expected_seq - 1, seq, "record content changed")
            prev, expected_seq = rec["hash"], expected_seq + 1
        return VerifyResult(True, expected_seq - 1)
