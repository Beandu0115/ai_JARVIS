"""
In-process metrics registry (Master Prompt §22.1, Phase 13).

Production-readiness gap this closes: "today 'is it working' means reading
raw log lines." This is deliberately *not* a Prometheus/StatsD client —
no new dependency, no network exporter — just a thread-safe in-memory
registry that the dashboard (§14) and a `/metrics` endpoint can both read
from live, the same "no separate copy of state to drift out of sync"
contract every other §14 dashboard section already follows (see
`ui/dashboard.py`).

Three metric shapes, matching what §22's gap analysis actually asked for:
  - **Counters** — monotonic (e.g. `mcp.calls.total`, `mcp.calls.errors`).
  - **Timers** — records durations, exposes count/avg/p95/max, used for
    per-provider and per-agent latency (e.g. `model.latency.claude`).
  - **Gauges** — last-known-value (e.g. `memory.records.count`).

Never fails silently (§0.2): recording a metric never raises regardless of
value shape, but reading an unknown metric name returns an honest "no data
yet" rather than a fabricated zero — callers can tell "never recorded" from
"recorded as zero."
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class TimerSnapshot:
    count: int
    total_s: float
    avg_s: float
    p95_s: float
    max_s: float


class MetricsRegistry:
    """One process-wide registry. Safe to share across threads — the UI
    server (§11) runs each request on its own thread, and this is read
    from a request handler while agents write to it concurrently."""

    def __init__(self, *, max_timer_samples: int = 500) -> None:
        # RLock, not Lock: `snapshot()` calls `self.timer()` for each timer
        # name while already holding the lock, and a plain Lock would
        # deadlock a thread against itself on that re-entrant call.
        self._lock = threading.RLock()
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, float] = {}
        self._timers: dict[str, list[float]] = {}
        self._max_timer_samples = max_timer_samples

    # -- counters ----------------------------------------------------------

    def increment(self, name: str, by: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + by

    def counter(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    # -- gauges --------------------------------------------------------------

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def gauge(self, name: str) -> float | None:
        with self._lock:
            return self._gauges.get(name)

    # -- timers --------------------------------------------------------------

    def record_timing(self, name: str, duration_s: float) -> None:
        with self._lock:
            samples = self._timers.setdefault(name, [])
            samples.append(duration_s)
            if len(samples) > self._max_timer_samples:
                # Drop oldest, not newest — recent latency matters more
                # than a long-dead sample for an "is it healthy right now"
                # dashboard.
                del samples[: len(samples) - self._max_timer_samples]

    def timer(self, name: str) -> TimerSnapshot | None:
        with self._lock:
            samples = self._timers.get(name)
            if not samples:
                return None
            ordered = sorted(samples)
            count = len(ordered)
            total = sum(ordered)
            p95_index = min(count - 1, int(round(count * 0.95)) - 1) if count else 0
            return TimerSnapshot(
                count=count,
                total_s=total,
                avg_s=total / count,
                p95_s=ordered[max(p95_index, 0)],
                max_s=ordered[-1],
            )

    def timed(self, name: str) -> "_TimerContext":
        """`with registry.timed("model.latency.claude"): ...` — records
        the elapsed wall time under `name` even if the block raises, so a
        slow *failure* still shows up in latency (§0.2: an error must not
        also erase the evidence that something was slow)."""
        return _TimerContext(self, name)

    # -- snapshot for dashboard / /metrics ------------------------------------

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "timers": {name: self.timer(name) for name in self._timers},
            }


@dataclass
class _TimerContext:
    registry: MetricsRegistry
    name: str
    _start: float = field(default=0.0, repr=False)

    def __enter__(self) -> "_TimerContext":
        self._start = time.monotonic()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.registry.record_timing(self.name, time.monotonic() - self._start)
