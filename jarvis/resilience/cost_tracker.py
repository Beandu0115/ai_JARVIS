"""
Cost/usage guardrails (Master Prompt §22.8, Phase 13).

Production-readiness gap this closes: the Planner (§5 table row 1)
deliberately fans out concurrent LLM calls across subtasks, and
`ModelRouter` (§4.2) can call any registered cloud provider — but nothing
in the system has ever capped *total* spend. A bug that causes a retry
loop or an over-eager fan-out turns into a real bill with zero warning,
the same failure mode `RateLimiter` (§10.2 #3) already prevents for
message *sends*, just for dollars instead of messages.

Deliberately independent of `RateLimiter` and `CircuitBreaker`, same
reasoning as `resilience/rate_limiter.py`'s own docstring: a scope grant
answers "is this ever allowed", a circuit breaker answers "is this
provider currently healthy", a rate limiter answers "how many calls
recently", and this answers "how much has this actually cost so far,
against a budget" — independent axes that must all hold.

Cost per call is caller-supplied (§0.3: never guessed/estimated inside
this module — token-to-dollar pricing changes per provider/model and
belongs at the call site, where the actual provider response is
available, not hardcoded here where it would silently go stale).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

logger = logging.getLogger("jarvis.resilience.cost_tracker")


class BudgetExceededError(Exception):
    """Raised in place of performing the call — never silently allowed
    through over-budget (§0.2's rate-limiter-style contract applied to
    spend instead of call count)."""

    def __init__(self, scope: str, spent: float, budget: float):
        self.scope = scope
        self.spent = spent
        self.budget = budget
        super().__init__(
            f"budget exceeded for '{scope}': ${spent:.4f} spent of ${budget:.4f} budget"
        )


@dataclass
class _ScopeLedger:
    budget: float | None
    spent: float = 0.0
    calls: int = 0


@dataclass
class CostEvent:
    scope: str
    amount: float
    timestamp: float
    metadata: dict[str, object] = field(default_factory=dict)


class CostTracker:
    """One tracker per process, shared across providers/agents. `scope`
    is caller-defined and hierarchical by convention (e.g.
    `"model.claude"`, `"stt.groq"`, `"total"`) — this module does no
    aggregation across scopes itself beyond what the caller asks for via
    `spent()`/`check_budget()` on a specific scope name, keeping it a
    simple ledger rather than a metrics system (`observability/metrics.py`
    already owns that job)."""

    def __init__(self) -> None:
        self._ledgers: dict[str, _ScopeLedger] = {}
        self._events: list[CostEvent] = []

    def set_budget(self, scope: str, budget: float | None) -> None:
        """`None` means unbounded — the default for any scope never
        explicitly given a budget, so adding cost tracking to a new
        provider never silently starts blocking calls that were working
        a moment ago."""
        ledger = self._ledgers.setdefault(scope, _ScopeLedger(budget=budget))
        ledger.budget = budget

    def check_budget(self, scope: str) -> None:
        """Raises `BudgetExceededError` if this scope is already over
        budget. Call *before* making the call whose cost isn't known yet
        — `record()` is what accounts for the call that just happened;
        this is the gate for the next one."""
        ledger = self._ledgers.get(scope)
        if ledger is None or ledger.budget is None:
            return
        if ledger.spent >= ledger.budget:
            raise BudgetExceededError(scope, ledger.spent, ledger.budget)

    def record(self, scope: str, amount: float, **metadata: object) -> None:
        if amount < 0:
            raise ValueError(f"cost amount must be non-negative, got {amount}")
        ledger = self._ledgers.setdefault(scope, _ScopeLedger(budget=None))
        ledger.spent += amount
        ledger.calls += 1
        self._events.append(
            CostEvent(scope=scope, amount=amount, timestamp=time.time(), metadata=dict(metadata))
        )
        if ledger.budget is not None and ledger.spent >= ledger.budget:
            logger.warning(
                "cost tracker: scope=%s over budget spent=$%.4f budget=$%.4f",
                scope,
                ledger.spent,
                ledger.budget,
            )
        else:
            logger.debug("cost tracker: scope=%s +$%.4f total=$%.4f", scope, amount, ledger.spent)

    def spent(self, scope: str) -> float:
        ledger = self._ledgers.get(scope)
        return ledger.spent if ledger is not None else 0.0

    def budget(self, scope: str) -> float | None:
        ledger = self._ledgers.get(scope)
        return ledger.budget if ledger is not None else None

    def total_spent(self) -> float:
        return sum(ledger.spent for ledger in self._ledgers.values())

    def summary(self) -> dict[str, dict[str, float | int | None]]:
        return {
            scope: {"spent": ledger.spent, "budget": ledger.budget, "calls": ledger.calls}
            for scope, ledger in self._ledgers.items()
        }

    def recent_events(self, limit: int = 20) -> list[CostEvent]:
        return list(reversed(self._events[-limit:]))
