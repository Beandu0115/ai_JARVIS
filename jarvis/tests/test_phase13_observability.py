"""
Phase 13 (Master Prompt §22.1-.4) - observability tests: `MetricsRegistry`,
`HealthRegistry`, `ErrorReporter`, `configure_logging`.
"""
from __future__ import annotations

import logging

from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.health import HealthRegistry, HealthResult, HealthState
from jarvis.observability.logging_config import configure_logging
from jarvis.observability.metrics import MetricsRegistry


# ---------------------------------------------------------------------------
# MetricsRegistry
# ---------------------------------------------------------------------------

def test_counter_increments():
    m = MetricsRegistry()
    m.increment("calls.total")
    m.increment("calls.total", by=4)
    assert m.counter("calls.total") == 5


def test_unknown_counter_is_zero_not_error():
    m = MetricsRegistry()
    assert m.counter("never.recorded") == 0


def test_gauge_last_value_wins():
    m = MetricsRegistry()
    m.set_gauge("memory.records", 3)
    m.set_gauge("memory.records", 7)
    assert m.gauge("memory.records") == 7


def test_unknown_gauge_returns_none_not_fabricated_zero():
    m = MetricsRegistry()
    assert m.gauge("never.set") is None


def test_timer_records_and_summarizes():
    m = MetricsRegistry()
    for d in (0.1, 0.2, 0.3):
        m.record_timing("latency", d)
    snap = m.timer("latency")
    assert snap is not None
    assert snap.count == 3
    assert 0.19 < snap.avg_s < 0.21
    assert snap.max_s == 0.3


def test_timed_context_manager_records_even_on_exception():
    m = MetricsRegistry()
    try:
        with m.timed("op"):
            raise ValueError("boom")
    except ValueError:
        pass
    snap = m.timer("op")
    assert snap is not None and snap.count == 1


def test_timer_caps_sample_count():
    m = MetricsRegistry(max_timer_samples=5)
    for i in range(10):
        m.record_timing("op", i)
    snap = m.timer("op")
    assert snap is not None
    assert snap.count == 5


def test_snapshot_includes_all_shapes():
    m = MetricsRegistry()
    m.increment("c")
    m.set_gauge("g", 1.0)
    m.record_timing("t", 0.05)
    snap = m.snapshot()
    assert "c" in snap["counters"]
    assert "g" in snap["gauges"]
    assert "t" in snap["timers"]


# ---------------------------------------------------------------------------
# HealthRegistry
# ---------------------------------------------------------------------------

def test_health_overall_is_healthy_when_all_checks_pass():
    reg = HealthRegistry()
    reg.register("a", lambda: HealthResult("a", HealthState.HEALTHY))
    reg.register("b", lambda: HealthResult("b", HealthState.HEALTHY))
    report = reg.run()
    assert report.overall == HealthState.HEALTHY


def test_health_overall_is_worst_of_any_check():
    reg = HealthRegistry()
    reg.register("a", lambda: HealthResult("a", HealthState.HEALTHY))
    reg.register("b", lambda: HealthResult("b", HealthState.DEGRADED))
    reg.register("c", lambda: HealthResult("c", HealthState.UNHEALTHY))
    report = reg.run()
    assert report.overall == HealthState.UNHEALTHY


def test_health_check_that_raises_is_reported_unhealthy_not_dropped():
    reg = HealthRegistry()

    def _broken():
        raise RuntimeError("db is down")

    reg.register("broken", _broken)
    report = reg.run()
    assert report.overall == HealthState.UNHEALTHY
    assert len(report.checks) == 1
    assert "db is down" in report.checks[0].detail


def test_health_report_as_dict_shape():
    reg = HealthRegistry()
    reg.register("a", lambda: HealthResult("a", HealthState.HEALTHY, "fine"))
    payload = reg.run().as_dict()
    assert payload["status"] == "healthy"
    assert payload["checks"][0]["name"] == "a"


# ---------------------------------------------------------------------------
# ErrorReporter
# ---------------------------------------------------------------------------

def test_error_reporter_captures_message_and_traceback():
    reporter = ErrorReporter()
    try:
        raise ValueError("something broke")
    except ValueError as exc:
        reporter.capture("test.component", exc)

    latest = reporter.latest()
    assert latest is not None
    assert latest.component == "test.component"
    assert "something broke" in latest.message
    assert "ValueError" in latest.traceback_text


def test_error_reporter_is_bounded_ring_buffer():
    reporter = ErrorReporter(max_events=3)
    for i in range(5):
        reporter.capture("c", ValueError(f"error {i}"))
    assert len(reporter) == 3
    # oldest dropped, newest kept
    assert "error 4" in reporter.latest().message  # type: ignore[union-attr]


def test_error_reporter_recent_returns_newest_first():
    reporter = ErrorReporter()
    reporter.capture("c", ValueError("first"))
    reporter.capture("c", ValueError("second"))
    recent = reporter.recent(limit=2)
    assert "second" in recent[0].message
    assert "first" in recent[1].message


def test_error_reporter_no_errors_yet():
    reporter = ErrorReporter()
    assert reporter.latest() is None
    assert reporter.recent() == []


# ---------------------------------------------------------------------------
# logging_config
# ---------------------------------------------------------------------------

def test_configure_logging_is_idempotent_and_does_not_duplicate_handlers():
    configure_logging(level="DEBUG")
    configure_logging(level="DEBUG")
    root = logging.getLogger("jarvis")
    assert len(root.handlers) == 1


def test_configure_logging_writes_rotating_file(tmp_path):
    log_file = tmp_path / "jarvis.log"
    configure_logging(level="INFO", log_file=log_file)
    logging.getLogger("jarvis.test").info("hello from test")
    assert log_file.exists()
    assert "hello from test" in log_file.read_text(encoding="utf-8")
