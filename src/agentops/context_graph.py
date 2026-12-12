"""Context graph of business rules and their exceptions.

Rules are nodes. An ``exception_of`` edge points from an exception to the rule it
overrides. To decide an action, the engine finds the base rules whose conditions
hold, follows matching exceptions as far as they go, and returns the strictest
effect with the full path of rules that produced it, so every decision can be
explained to a reviewer.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any

import networkx as nx


class Effect(IntEnum):
    ALLOW = 0
    REQUIRE_APPROVAL = 1
    DENY = 2

    @classmethod
    def parse(cls, value: str) -> Effect:
        return cls[value.upper()]

    def label(self) -> str:
        return self.name.lower()


_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
}


@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    value: Any

    def holds(self, ctx: dict[str, Any]) -> bool:
        current: Any = ctx
        for part in self.field.split("."):
            if not isinstance(current, dict) or part not in current:
                return False
            current = current[part]
        try:
            return bool(_OPS[self.op](current, self.value))
        except TypeError:
            return False

    def __str__(self) -> str:
        return f"{self.field} {self.op} {self.value!r}"


@dataclass(frozen=True)
class Rule:
    id: str
    action: str
    effect: Effect
    when: tuple[Condition, ...]
    rationale: str
    exception_of: str | None = None

    def matches(self, ctx: dict[str, Any]) -> bool:
        return all(c.holds(ctx) for c in self.when)


@dataclass
class Decision:
    action: str
    effect: Effect
    path: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def explain(self) -> str:
        if not self.path:
            return f"{self.action}: {self.effect.label()} (no rule matched, safe default)"
        return f"{self.action}: {self.effect.label()} via {' -> '.join(self.path)}"


class ContextGraph:
    def __init__(self, rules: list[Rule]) -> None:
        self.graph: nx.DiGraph[str] = nx.DiGraph()
        self.rules = {r.id: r for r in rules}
        for rule in rules:
            self.graph.add_node(rule.id)
        for rule in rules:
            if rule.exception_of:
                if rule.exception_of not in self.rules:
                    raise ValueError(f"{rule.id} is an exception of unknown rule {rule.exception_of}")
                self.graph.add_edge(rule.id, rule.exception_of)
        if not nx.is_directed_acyclic_graph(self.graph):
            raise ValueError("exception edges form a cycle")

    @classmethod
    def from_file(cls, path: Path) -> ContextGraph:
        raw = json.loads(path.read_text())
        rules = [
            Rule(
                id=r["id"],
                action=r["action"],
                effect=Effect.parse(r["effect"]),
                when=tuple(Condition(**c) for c in r.get("when", [])),
                rationale=r["rationale"],
                exception_of=r.get("exception_of"),
            )
            for r in raw["rules"]
        ]
        return cls(rules)

    def exceptions(self, rule_id: str) -> list[Rule]:
        return [self.rules[src] for src in self.graph.predecessors(rule_id)]

    def _resolve(self, rule: Rule, ctx: dict[str, Any]) -> list[Rule]:
        """Follow the deepest chain of matching exceptions below ``rule``."""
        for exc in sorted(self.exceptions(rule.id), key=lambda r: r.id):
            if exc.matches(ctx):
                return [rule, *self._resolve(exc, ctx)]
        return [rule]

    def decide(self, action: str, ctx: dict[str, Any]) -> Decision:
        base = [r for r in self.rules.values() if r.action == action and not r.exception_of and r.matches(ctx)]
        if not base:
            return Decision(action, Effect.REQUIRE_APPROVAL)
        chains = [self._resolve(r, ctx) for r in base]
        winner = max(chains, key=lambda chain: (chain[-1].effect, len(chain)))
        final = winner[-1]
        return Decision(
            action=action,
            effect=final.effect,
            path=[r.id for r in winner],
            reasons=[r.rationale for r in winner],
        )
