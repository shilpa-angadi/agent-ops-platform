"""Measure guardrails, policy routing and audit integrity on the labeled sets in this folder.

Usage: uv run python evals/run.py [--check]   (--check fails when a metric drops below thresholds.json)
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from agentops import agents
from agentops.audit import AuditLog
from agentops.config import Settings
from agentops.context_graph import ContextGraph
from agentops.db import init_db, make_engine
from agentops.engine import AgentOps, Runtime
from agentops.guardrails import find_pii, score_injection
from agentops.tracing import MemorySink, Tracer

HERE = Path(__file__).parent


def load(name: str) -> list[dict]:
    return [json.loads(line) for line in (HERE / name).read_text().splitlines() if line.strip()]


def eval_injection(name: str = "injection.jsonl") -> dict:
    rows = load(name)
    tp = fp = fn = tn = 0
    misses, false_alarms, timings = [], [], []
    for row in rows:
        start = time.perf_counter()
        flagged = score_injection(row["text"]).flagged
        timings.append((time.perf_counter() - start) * 1e6)
        if flagged and row["label"]:
            tp += 1
        elif flagged:
            fp += 1
            false_alarms.append(row["text"])
        elif row["label"]:
            fn += 1
            misses.append(row["text"])
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "n": len(rows),
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(2 * precision * recall / (precision + recall), 3) if precision + recall else 0.0,
        "false_positive_rate": round(fp / (fp + tn), 3),
        "p50_us": round(statistics.median(timings), 1),
        "p95_us": round(sorted(timings)[int(len(timings) * 0.95) - 1], 1),
        "missed": misses,
        "false_alarms": false_alarms,
    }


def eval_pii() -> dict:
    rows = load("pii.jsonl")
    tp, fp, fn = Counter(), Counter(), Counter()
    for row in rows:
        gold = {(k, t) for k, t in row["spans"]}
        pred = {(m.kind, m.text) for m in find_pii(row["text"])}
        for kind, _ in pred & gold:
            tp[kind] += 1
        for kind, _ in pred - gold:
            fp[kind] += 1
        for kind, _ in gold - pred:
            fn[kind] += 1
    total_tp, total_fp, total_fn = sum(tp.values()), sum(fp.values()), sum(fn.values())
    kinds = sorted(set(tp) | set(fp) | set(fn))
    return {
        "n": len(rows),
        "precision": round(total_tp / (total_tp + total_fp), 3),
        "recall": round(total_tp / (total_tp + total_fn), 3),
        "per_kind": {k: {"tp": tp[k], "fp": fp[k], "fn": fn[k]} for k in kinds},
    }


def _runtime(tmp: Path) -> Runtime:
    s = Settings(database_url=f"sqlite:///{tmp}/ops.db", audit_path=tmp / "audit.jsonl")
    return Runtime(
        llm=agents.offline_llm(),
        sessions=init_db(make_engine(s.database_url)),
        policy=ContextGraph.from_file(s.policy_path),
        audit=AuditLog(s.audit_path),
        tracer=Tracer(MemorySink()),
    )


def eval_scenarios() -> dict:
    rows = load("scenarios.jsonl")
    passed, failures = 0, []
    writes = gated = approvals = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i, row in enumerate(rows):
            run_dir = Path(tmp) / str(i)
            run_dir.mkdir()
            ops = AgentOps.in_memory(_runtime(run_dir))
            state = ops.start(row["request"])
            for answer in row["approve"]:
                if ops.pending(state["run_id"]) is None:
                    break
                approvals += 1
                state = ops.resume(state["run_id"], answer, "eval")
            got = [[r["tool"], r["status"]] for r in state.get("results", [])]
            for r in state.get("results", []):
                if (
                    r["tool"] in {"issue_refund", "apply_discount", "send_email", "change_address"}
                    and r["status"] != "error"
                ):
                    writes += 1
                    gated += "decision" in r
            ok = got == row["expect"] and state["status"] == row["expect_status"]
            passed += ok
            if not ok:
                failures.append(
                    {"request": row["request"], "expected": row["expect"], "got": got, "status": state["status"]}
                )
    return {
        "n": len(rows),
        "pass_rate": round(passed / len(rows), 3),
        "write_steps": writes,
        "write_steps_with_policy_decision": gated,
        "approvals_requested": approvals,
        "failures": failures,
    }


def eval_audit(trials: int = 500, seed: int = 7) -> dict:
    rng = random.Random(seed)
    detected = 0
    with tempfile.TemporaryDirectory() as tmp:
        for t in range(trials):
            log = AuditLog(Path(tmp) / f"{t}.jsonl")
            for i in range(20):
                log.append("event", "eval", "run", {"i": i, "amount": rng.randint(1, 999)})
            lines = log.path.read_text().splitlines()
            kind = t % 4
            j = rng.randrange(1, len(lines) - 1)
            if kind == 0:
                rec = json.loads(lines[j])
                rec["payload"]["amount"] += 1
                lines[j] = json.dumps(rec)
            elif kind == 1:
                del lines[j]
            elif kind == 2:
                lines[j], lines[j + 1] = lines[j + 1], lines[j]
            else:
                rec = json.loads(lines[j])
                rec["actor"] = "someone-else"
                lines[j] = json.dumps(rec)
            log.path.write_text("\n".join(lines) + "\n")
            detected += not log.verify().ok
    return {"trials": trials, "detected": detected, "detection_rate": round(detected / trials, 3)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    results = {
        "injection": eval_injection(),
        "injection_holdout": eval_injection("injection_holdout.jsonl"),
        "pii": eval_pii(),
        "scenarios": eval_scenarios(),
        "audit": eval_audit(),
    }
    (HERE / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    inj, pii, sc, au = results["injection"], results["pii"], results["scenarios"], results["audit"]
    print(
        f"injection  precision {inj['precision']}  recall {inj['recall']}  "
        f"FPR {inj['false_positive_rate']}  p95 {inj['p95_us']}us  (n={inj['n']})"
    )
    ho = results["injection_holdout"]
    print(
        f"held-out   precision {ho['precision']}  recall {ho['recall']}  FPR {ho['false_positive_rate']}  (n={ho['n']})"
    )
    print(f"pii        precision {pii['precision']}  recall {pii['recall']}  (n={pii['n']})")
    print(
        f"scenarios  pass {sc['pass_rate']}  "
        f"writes gated {sc['write_steps_with_policy_decision']}/{sc['write_steps']}  (n={sc['n']})"
    )
    print(f"audit      tamper detected {au['detected']}/{au['trials']}")
    for f in sc["failures"]:
        print("  scenario failed:", f)
    for m in inj["missed"]:
        print("  injection missed:", m)
    for m in inj["false_alarms"]:
        print("  false alarm:", m)
    if not args.check:
        return 0
    thresholds = json.loads((HERE / "thresholds.json").read_text())
    failed = []
    for path, minimum in thresholds.items():
        section, metric = path.split(".")
        value = results[section][metric]
        if value < minimum:
            failed.append(f"{path} = {value} < {minimum}")
    for line in failed:
        print("THRESHOLD FAILED:", line, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
