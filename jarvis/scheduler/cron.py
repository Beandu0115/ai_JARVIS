"""
Minimal cron-expression matcher (Master Prompt Phase 24, §25).

Stdlib-only, no third-party cron/scheduling dependency - same "don't
import a library for something this small and this security-adjacent"
posture the rest of this codebase applies to hashing, TOTP, and JSON
persistence. Standard 5-field crontab syntax: `minute hour day month
weekday`, each field one of `*`, a number, a comma list (`1,2,3`), a
range (`1-5`), or a step (`*/15`, `1-30/5`).

`cron_matches` is a pure function (expression, datetime) -> bool - the
caller (`TaskScheduler`) owns *when* it's called and how often, this
module only owns *whether a given instant matches*.
"""
from __future__ import annotations

from datetime import datetime

_FIELD_RANGES = {
    0: (0, 59),  # minute
    1: (0, 23),  # hour
    2: (1, 31),  # day of month
    3: (1, 12),  # month
    4: (0, 6),  # weekday, 0=Monday (datetime.weekday()) - Sunday=6
}


class InvalidCronExpressionError(Exception):
    """Raised for a malformed cron string - never silently ignored/treated
    as 'never fires' or 'always fires' (§0.2)."""


def _parse_field(raw: str, field_index: int) -> set[int]:
    lo, hi = _FIELD_RANGES[field_index]
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise InvalidCronExpressionError(f"empty field segment in {raw!r}")

        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            try:
                step = int(step_str)
            except ValueError as exc:
                raise InvalidCronExpressionError(f"invalid step in {part!r}") from exc
            if step <= 0:
                raise InvalidCronExpressionError(f"step must be positive in {part!r}")
        else:
            base = part

        if base == "*":
            range_lo, range_hi = lo, hi
        elif "-" in base:
            try:
                range_lo, range_hi = (int(x) for x in base.split("-", 1))
            except ValueError as exc:
                raise InvalidCronExpressionError(f"invalid range in {part!r}") from exc
        else:
            try:
                single = int(base)
            except ValueError as exc:
                raise InvalidCronExpressionError(f"invalid value in {part!r}") from exc
            range_lo = range_hi = single

        if not (lo <= range_lo <= hi) or not (lo <= range_hi <= hi) or range_lo > range_hi:
            raise InvalidCronExpressionError(f"field value out of range in {part!r} (expected {lo}-{hi})")

        values.update(v for v in range(range_lo, range_hi + 1) if (v - range_lo) % step == 0)

    return values


def parse_cron(expression: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    fields = expression.strip().split()
    if len(fields) != 5:
        raise InvalidCronExpressionError(
            f"expected 5 space-separated fields (minute hour day month weekday), got {expression!r}"
        )
    return tuple(_parse_field(fields[i], i) for i in range(5))  # type: ignore[return-value]


def cron_matches(expression: str, when: datetime) -> bool:
    minutes, hours, days, months, weekdays = parse_cron(expression)
    return (
        when.minute in minutes
        and when.hour in hours
        and when.day in days
        and when.month in months
        and when.weekday() in weekdays
    )
