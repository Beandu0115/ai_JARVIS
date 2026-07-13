"""
Rate limiter (Master Prompt §10.2 #3, Phase 8).

"Rate-limited sends (an agent should never be able to send 500 messages
in a minute even if instructed to)". This is deliberately independent of
the permission broker (§10.1) and the confirmation queue (§14): a scope
grant answers "is this agent ever allowed to send", confirmation answers
"did a human approve this specific send", and this answers "how many
sends have actually gone out recently, regardless of who approved them".
All three must hold for a send to succeed - this module only owns the
third one, and holds it in the MCP server itself (not the agent) so it
applies even if some future caller talks to the server directly.

A sliding time window, not a fixed-bucket-per-minute counter, so a burst
straddling a window boundary can't double the effective limit.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


class RateLimitExceededError(Exception):
    """Raised in place of performing the call - never silently dropped or
    queued invisibly (§0.2 applies here too: a rate-limited send must be a
    visible error the caller/agent can react to, not a swallowed no-op)."""

    def __init__(self, name: str, max_calls: int, window_s: float):
        self.name = name
        self.max_calls = max_calls
        self.window_s = window_s
        super().__init__(
            f"rate limit exceeded for '{name}': max {max_calls} calls per {window_s}s"
        )


@dataclass
class RateLimiter:
    name: str
    max_calls: int
    window_s: float = 60.0
    _timestamps: list[float] = field(default_factory=list, repr=False)

    def check(self) -> None:
        """Records this call attempt and raises if it would exceed the
        limit. Call exactly once per attempted send, at the point of
        execution - not at draft time, since a draft never leaves the
        system and shouldn't count against the send budget."""
        now = time.time()
        cutoff = now - self.window_s
        self._timestamps = [t for t in self._timestamps if t > cutoff]
        if len(self._timestamps) >= self.max_calls:
            raise RateLimitExceededError(self.name, self.max_calls, self.window_s)
        self._timestamps.append(now)

    def current_count(self) -> int:
        now = time.time()
        cutoff = now - self.window_s
        self._timestamps = [t for t in self._timestamps if t > cutoff]
        return len(self._timestamps)
