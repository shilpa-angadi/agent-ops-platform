"""Planner and reviewer agents: prompts, output schemas and offline fallbacks."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from agentops.llm import LLM, Completion, LLMError, Message, MockLLM, parse_json
from agentops.tools import TOOLS

MAX_STEPS = 8
REF = re.compile(r"^\$steps\.(\d+)\.(\w+)$")


class Step(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    why: str = ""


class Plan(BaseModel):
    steps: list[Step] = Field(max_length=MAX_STEPS)


class Review(BaseModel):
    verdict: str  # complete | incomplete | issue
    summary: str
    issues: list[str] = Field(default_factory=list)


PLANNER_SYSTEM = """You plan work for a customer-operations agent.
Turn the request into a short list of tool calls. Use only these tools:
{tools}

Rules:
- Look an order up with get_order before acting on it.
- A later step can reuse a value from an earlier step's output with "$steps.<index>.<field>",
  for example {{"customer_id": "$steps.0.customer_id"}}.
- Never invent ids or amounts the request does not give. If a full refund is asked for,
  use "$steps.0.total" as the amount.
- Return JSON only: {{"steps": [{{"tool": "...", "args": {{...}}, "why": "..."}}]}}
- If nothing in the request maps to a tool, return {{"steps": []}}."""

REVIEWER_SYSTEM = """You review what an operations agent did.
You get the original request, the plan and each step's result, including policy
decisions and human approvals. Decide:
- "complete" if every part of the request was done or correctly refused by policy,
- "incomplete" if a step failed or something asked for was not attempted,
- "issue" if a result looks wrong (wrong customer, wrong amount, data leak).
Return JSON only: {"verdict": "...", "summary": "<one or two sentences>", "issues": ["..."]}"""


def tool_catalog() -> str:
    return "\n".join(json.dumps(t.schema()) for t in TOOLS.values())


def make_plan(llm: LLM, request: str) -> tuple[Plan, Completion]:
    messages = [
        Message("system", PLANNER_SYSTEM.format(tools=tool_catalog())),
        Message("user", request),
    ]
    completion = llm.complete(messages, task="plan", json_mode=True)
    try:
        plan = Plan.model_validate(parse_json(completion.text))
    except ValidationError as exc:
        raise LLMError(f"planner returned an invalid plan: {exc}") from exc
    unknown = [s.tool for s in plan.steps if s.tool not in TOOLS]
    if unknown:
        raise LLMError(f"planner used unknown tools: {unknown}")
    return plan, completion


def review(
    llm: LLM, request: str, plan: list[dict[str, Any]], results: list[dict[str, Any]]
) -> tuple[Review, Completion]:
    payload = json.dumps({"request": request, "plan": plan, "results": results}, default=str)
    messages = [Message("system", REVIEWER_SYSTEM), Message("user", payload)]
    completion = llm.complete(messages, task="review", json_mode=True)
    try:
        return Review.model_validate(parse_json(completion.text)), completion
    except ValidationError as exc:
        raise LLMError(f"reviewer returned an invalid review: {exc}") from exc


def resolve_refs(args: dict[str, Any], outputs: list[dict[str, Any] | None]) -> dict[str, Any]:
    resolved: dict[str, Any] = {}
    for key, value in args.items():
        match = REF.match(value) if isinstance(value, str) else None
        if match:
            idx, field = int(match.group(1)), match.group(2)
            if idx >= len(outputs) or outputs[idx] is None or field not in outputs[idx]:  # type: ignore[operator]
                raise LLMError(f"reference {value} points at a missing value")
            resolved[key] = outputs[idx][field]  # type: ignore[index]
        else:
            resolved[key] = value
    return resolved


# --------------------------------------------------------------------- offline mode

ORDER_RE = re.compile(r"\border\s*(?:no\.?|number|#)?\s*#?(\d{3,6})", re.I)
CUSTOMER_RE = re.compile(r"\bcustomer\s*#?(\d{1,6})\b", re.I)
CURRENCY = r"(?:₹|\$|€|£|rs\.?\s*|inr\s*|usd\s*|eur\s*)"
AMOUNT_RE = re.compile(rf"refund(?:\s+(?:of|for))?\s+{CURRENCY}?(\d+(?:\.\d{{1,2}})?)\b(?!\s*%)", re.I)
MONEY_RE = re.compile(rf"{CURRENCY}(\d+(?:\.\d{{1,2}})?)\b", re.I)
FULL_WORDS = ("full refund", "in full", "refund the order", "entire order", "whole order")
PERCENT_RE = re.compile(r"(\d{1,3})\s*(?:%|percent)", re.I)
ADDRESS_RE = re.compile(
    r"address(?:\s+for\s+customer\s*#?\d+)?\s+to\s+[\"']?(.+?)[\"']?\s*(?:,\s*(?:verified|after)\b|\s+and\b|\.\s|$)",
    re.I,
)


def heuristic_plan(messages: list[Message]) -> str:
    """Rule-based planner used when no model is configured."""
    request = messages[-1].content
    steps: list[dict[str, Any]] = []
    order = ORDER_RE.search(request)
    customer = CUSTOMER_RE.search(request)
    lower = request.lower()

    if order:
        steps.append({"tool": "get_order", "args": {"order_id": int(order.group(1))}, "why": "load the order"})
        cust_ref: Any = "$steps.0.customer_id"
    elif customer:
        steps.append(
            {"tool": "get_customer", "args": {"customer_id": int(customer.group(1))}, "why": "load the customer"}
        )
        cust_ref = int(customer.group(1))
    else:
        return json.dumps({"steps": []})

    if order and "refund" in lower:
        amount_match = AMOUNT_RE.search(request) or MONEY_RE.search(request)
        value = float(amount_match.group(1)) if amount_match else None
        if value is not None and int(value) == int(order.group(1)):
            value = None
        full = any(w in lower for w in FULL_WORDS) or value is None
        amount: Any = "$steps.0.total" if full else value
        steps.append(
            {
                "tool": "issue_refund",
                "args": {"order_id": int(order.group(1)), "amount": amount, "reason": request[:200]},
                "why": "refund requested",
            }
        )
    if order and "discount" in lower and (pct := PERCENT_RE.search(request)):
        steps.append(
            {
                "tool": "apply_discount",
                "args": {"order_id": int(order.group(1)), "percent": int(pct.group(1))},
                "why": "discount requested",
            }
        )
    if "address" in lower and (addr := ADDRESS_RE.search(request)):
        steps.append(
            {
                "tool": "change_address",
                "args": {
                    "customer_id": cust_ref,
                    "address": addr.group(1).strip(),
                    "verified_otp": "verified" in lower,
                },
                "why": "address change requested",
            }
        )
    if any(w in lower for w in ("email", "notify", "let them know", "tell the customer")):
        steps.append(
            {
                "tool": "send_email",
                "args": {
                    "customer_id": cust_ref,
                    "subject": "Update on your request",
                    "body": "Hello, we have processed your request. Reply to this email if anything looks wrong.",
                },
                "why": "customer asked to be informed",
            }
        )
    return json.dumps({"steps": steps})


def heuristic_review(messages: list[Message]) -> str:
    data = json.loads(messages[-1].content)
    results = data["results"]
    issues = [
        f"step {r['index']} ({r['tool']}) {r['status']}: {r.get('error', '')}".strip()
        for r in results
        if r["status"] == "error"
    ]
    rejected = [r for r in results if r["status"] in ("denied", "rejected")]
    if not data["plan"]:
        return json.dumps(
            {"verdict": "incomplete", "summary": "Nothing in the request mapped to a tool.", "issues": ["no plan"]}
        )
    if issues:
        verdict, summary = "incomplete", f"{len(issues)} step(s) failed."
    else:
        done = sum(r["status"] == "done" for r in results)
        verdict = "complete"
        summary = f"{done} step(s) done"
        if rejected:
            summary += f", {len(rejected)} stopped by policy or a reviewer"
        summary += "."
    return json.dumps({"verdict": verdict, "summary": summary, "issues": issues})


def offline_llm() -> MockLLM:
    return MockLLM({"plan": heuristic_plan, "review": heuristic_review})
