"""
Structured / rotated logging setup (Master Prompt §22.2, Phase 13).

Production-readiness gap this closes: every module in this codebase
already does the right thing (`logger = logging.getLogger("jarvis.x")`,
never `print`), but nothing ever called `logging.basicConfig`-equivalent
setup with rotation or a JSON formatter — so in practice logs went to
stderr, unrotated, unstructured, exactly as `config/settings.py`'s
`logging.json` flag has been promising to control since Phase 0 without
ever being wired to anything (§0.11's "stale metadata nobody trusts" rule
applies here: an honored-in-name-only config key is its own violation).

This module is the thing that actually reads `logging.*` config and wires
it to real handlers. Call `configure_logging(config)` exactly once, at the
top of the app entrypoint (`boot/app.py`), before any other module logs.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import time
from pathlib import Path
from typing import Any


class JSONFormatter(logging.Formatter):
    """One JSON object per line — the shape a log-shipping/observability
    pipeline expects, without pulling in a logging framework dependency
    (§0.9: this is a formatter, not new infrastructure)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload)


_PLAIN_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def configure_logging(
    *,
    level: str = "INFO",
    json_output: bool = False,
    log_file: str | Path | None = None,
    max_bytes: int = 5_000_000,
    backup_count: int = 5,
) -> None:
    """Idempotent: safe to call more than once (e.g. once from
    `boot/app.py`, once again from a test fixture) — always clears and
    re-installs handlers on the root `jarvis` logger rather than stacking
    duplicate handlers, which would otherwise double every log line on a
    second call."""
    root = logging.getLogger("jarvis")
    root.setLevel(level.upper())
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter: logging.Formatter = JSONFormatter() if json_output else logging.Formatter(_PLAIN_FORMAT)

    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    root.propagate = False
    root.info(
        "logging configured level=%s json=%s log_file=%s", level.upper(), json_output, log_file
    )


def configure_logging_from_config(config: Any) -> None:
    """Convenience wrapper reading the existing `config/settings.py`
    `Config` object's `logging.*` keys directly, so `boot/app.py` doesn't
    need to know the individual key names."""
    configure_logging(
        level=config.get("logging.level", "INFO"),
        json_output=bool(config.get("logging.json", False)),
        log_file=config.get("logging.file"),
        max_bytes=int(config.get("logging.max_bytes", 5_000_000)),
        backup_count=int(config.get("logging.backup_count", 5)),
    )
