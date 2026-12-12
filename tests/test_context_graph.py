import pytest

from agentops.config import Settings
from agentops.context_graph import Condition, ContextGraph, Effect, Rule


def ctx(amount: float, tier: str = "standard", refunds: int = 0, days: int = 5, defect: bool = False) -> dict:
    return {
        "amount": amount,
        "customer": {"tier": tier, "refunds_90d": refunds},
        "order": {"days_since_delivery": days, "defect": defect},
    }


@pytest.fixture
def graph() -> ContextGraph:
    return ContextGraph.from_file(Settings().policy_path)


@pytest.mark.parametrize(
    ("context", "effect", "path"),
    [
        (ctx(50), Effect.ALLOW, ["refund.small"]),
        (ctx(150), Effect.REQUIRE_APPROVAL, ["refund.large"]),
        (ctx(400, tier="enterprise"), Effect.ALLOW, ["refund.large", "refund.large.enterprise"]),
        (ctx(1500, tier="enterprise"), Effect.REQUIRE_APPROVAL, ["refund.large"]),
        (ctx(50, days=45), Effect.DENY, ["refund.window"]),
        (ctx(50, days=45, defect=True), Effect.REQUIRE_APPROVAL, ["refund.window", "refund.window.defect"]),
        (ctx(50, refunds=3), Effect.DENY, ["refund.abuse"]),
        (ctx(50, refunds=4, tier="enterprise"), Effect.REQUIRE_APPROVAL, ["refund.abuse", "refund.abuse.enterprise"]),
    ],
)
def test_refund_decisions(graph: ContextGraph, context: dict, effect: Effect, path: list[str]) -> None:
    decision = graph.decide("issue_refund", context)
    assert decision.effect is effect
    assert decision.path == path


def test_unknown_action_defaults_to_approval(graph: ContextGraph) -> None:
    decision = graph.decide("wire_transfer", {})
    assert decision.effect is Effect.REQUIRE_APPROVAL
    assert "safe default" in decision.explain()


def test_missing_field_does_not_match() -> None:
    assert not Condition("customer.tier", "==", "enterprise").holds({"customer": {}})
    assert not Condition("amount", ">", 5).holds({"amount": "abc"})


def test_cycle_rejected() -> None:
    a = Rule("a", "x", Effect.ALLOW, (), "", exception_of="b")
    b = Rule("b", "x", Effect.DENY, (), "", exception_of="a")
    with pytest.raises(ValueError, match="cycle"):
        ContextGraph([a, b])


def test_unknown_parent_rejected() -> None:
    with pytest.raises(ValueError, match="unknown rule"):
        ContextGraph([Rule("a", "x", Effect.ALLOW, (), "", exception_of="missing")])
