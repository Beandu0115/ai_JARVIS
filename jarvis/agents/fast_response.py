"""
Fast-Response Agent (Master Prompt §5, table row 7).

"Instant handling of trivial commands" - backed by SLM only, with
"None - device-local only" for MCP servers (§5 table). This is the other
half of the §4.2 two-tier routing model, alongside `PlannerAgent`
(§5 table row 1, also "no MCP scopes of its own"): a cheap on-device
classifier decides trivial-vs-not, and this agent is only ever the
"trivial" branch. Like `PlannerAgent`, it deliberately does not subclass
`agents.base.Agent` - there is no `gateway`/`broker` to hold, because there
is nothing for it to ever call through them. Granting this agent an MCP
scope would be granting capability the table explicitly says it never
gets.

Escalation is never silent (§0.2 applied to routing, not just tool calls):
`handle()` always returns a `FastResponseResult` whose `handled` flag the
caller must check - a non-trivial request or an SLM failure both result in
`handled=False` with a real `escalate_reason`, never a swallowed/ignored
request. The intended caller is the Planner/Orchestrator (§4.2: "escalate"
means "hand to the full agent stack"), typically via
`planner.register_capability("fast_response.try", agent.handle)` with the
Planner's own escalation path handling `handled=False` results, though
nothing here depends on the Planner specifically.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from jarvis.models.slm.router import SLMRouter, SLMUnavailableError

logger = logging.getLogger("jarvis.agents.fast_response")


@dataclass
class FastResponseResult:
    handled: bool
    text: str | None = None
    escalate_reason: str | None = None


@dataclass
class FastResponseAgent:
    slm: SLMRouter
    agent_id: str = "agent.fast_response"

    async def handle(self, text: str) -> FastResponseResult:
        """
        Never raises on a request it can't handle - "not trivial" and
        "SLM failed" are both ordinary, expected outcomes here, not
        exceptional ones; both are reported as an explicit escalation
        rather than an exception, so a Planner-style caller can treat
        "escalate" as data, not error-handling.
        """
        if not self.slm.is_trivial(text):
            logger.info("fast_response escalating (not trivial) text=%r", text[:80])
            return FastResponseResult(handled=False, escalate_reason="not classified as trivial")

        try:
            response = await self.slm.respond(text)
        except SLMUnavailableError as exc:
            # The SLM tier has no further local fallback of its own (it
            # *is* the fallback tier for the LLM - see models/slm/base.py).
            # Its own failure therefore escalates one level further, same
            # shape as ModelRouter's cloud-fails-so-fall-back-to-local
            # pattern, just with "escalate to the full agent stack" as
            # this class's only remaining fallback.
            logger.warning("fast_response SLM failed, escalating text=%r error=%s", text[:80], exc)
            return FastResponseResult(handled=False, escalate_reason=f"SLM unavailable: {exc}")

        return FastResponseResult(handled=True, text=response.text)
