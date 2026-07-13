"""
Health-check aggregator (Master Prompt §22.4, Phase 13).

Production-readiness gap this closes: no way to ask "is JARVIS actually
working" other than reading logs. `HealthRegistry` collects named,
independent `HealthCheck` callables (e.g. "model router has a healthy
default provider", "memory store loaded", "MCP gateway has servers
registered") and aggregates them into one overall status a process
supervisor (systemd `ExecStartPost`, a container orchestrator, or just a
person hitting `/healthz`) can read in one call.

Follows the same §0.2 contract as everything else here: a check that
raises is reported as `unhealthy` with the exception message, never
silently dropped from the report.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

logger = logging.getLogger("jarvis.observability.health")


class HealthState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


@dataclass
class HealthResult:
    name: str
    state: HealthState
    detail: str = ""


HealthCheckFn = Callable[[], HealthResult]


@dataclass
class HealthReport:
    overall: HealthState
    checks: list[HealthResult]
    generated_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.overall.value,
            "generated_at": self.generated_at,
            "checks": [
                {"name": c.name, "state": c.state.value, "detail": c.detail} for c in self.checks
            ],
        }


class HealthRegistry:
    """Overall status is the *worst* of any individual check
    (unhealthy > degraded > healthy) — a health endpoint that reports
    "healthy" while one subsystem is actually down would itself be a
    §0.2 violation."""

    def __init__(self) -> None:
        self._checks: dict[str, HealthCheckFn] = {}

    def register(self, name: str, check: HealthCheckFn) -> None:
        self._checks[name] = check

    def run(self) -> HealthReport:
        results: list[HealthResult] = []
        for name, check in self._checks.items():
            try:
                result = check()
            except Exception as exc:  # noqa: BLE001 - a check failing must not crash the report
                logger.exception("health check raised name=%s", name)
                result = HealthResult(name=name, state=HealthState.UNHEALTHY, detail=str(exc))
            results.append(result)

        if any(r.state == HealthState.UNHEALTHY for r in results):
            overall = HealthState.UNHEALTHY
        elif any(r.state == HealthState.DEGRADED for r in results):
            overall = HealthState.DEGRADED
        else:
            overall = HealthState.HEALTHY

        return HealthReport(overall=overall, checks=results)
