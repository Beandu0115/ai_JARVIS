"""
Phase 13 (Master Prompt §22.8) - `CostTracker` tests.
"""
from __future__ import annotations

import pytest

from jarvis.resilience.cost_tracker import BudgetExceededError, CostTracker


def test_record_accumulates_spend():
    tracker = CostTracker()
    tracker.record("model.claude", 0.05)
    tracker.record("model.claude", 0.03)
    assert tracker.spent("model.claude") == pytest.approx(0.08)


def test_unbounded_scope_never_raises():
    tracker = CostTracker()
    for _ in range(100):
        tracker.check_budget("model.claude")  # no budget set — should never raise
    tracker.record("model.claude", 1000.0)
    tracker.check_budget("model.claude")  # still no budget — still fine


def test_check_budget_raises_once_over_budget():
    tracker = CostTracker()
    tracker.set_budget("model.claude", 1.0)
    tracker.record("model.claude", 1.0)
    with pytest.raises(BudgetExceededError):
        tracker.check_budget("model.claude")


def test_check_budget_passes_while_under_budget():
    tracker = CostTracker()
    tracker.set_budget("model.claude", 10.0)
    tracker.record("model.claude", 5.0)
    tracker.check_budget("model.claude")  # should not raise


def test_negative_amount_rejected():
    tracker = CostTracker()
    with pytest.raises(ValueError):
        tracker.record("model.claude", -1.0)


def test_scopes_are_independent():
    tracker = CostTracker()
    tracker.set_budget("model.claude", 1.0)
    tracker.record("model.claude", 1.0)
    tracker.record("stt.groq", 0.5)  # unrelated scope, no budget
    tracker.check_budget("stt.groq")  # should not raise
    with pytest.raises(BudgetExceededError):
        tracker.check_budget("model.claude")


def test_total_spent_sums_all_scopes():
    tracker = CostTracker()
    tracker.record("a", 1.0)
    tracker.record("b", 2.5)
    assert tracker.total_spent() == pytest.approx(3.5)


def test_summary_reports_spent_budget_and_calls():
    tracker = CostTracker()
    tracker.set_budget("a", 5.0)
    tracker.record("a", 1.0)
    tracker.record("a", 1.0)
    summary = tracker.summary()
    assert summary["a"]["spent"] == pytest.approx(2.0)
    assert summary["a"]["budget"] == pytest.approx(5.0)
    assert summary["a"]["calls"] == 2


def test_recent_events_newest_first():
    tracker = CostTracker()
    tracker.record("a", 1.0, note="first")
    tracker.record("a", 2.0, note="second")
    events = tracker.recent_events(limit=2)
    assert events[0].metadata["note"] == "second"
    assert events[1].metadata["note"] == "first"
