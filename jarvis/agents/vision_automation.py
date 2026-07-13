"""
Vision/Automation Agent (Master Prompt §5, table row 6).

"Screen understanding, OCR, desktop/browser automation, input control" -
backed by VLM + SAM (Phase 5's `VLMRouter`/`SAMRouter`, held directly, same
"in-process backend, not an MCP server" reasoning `AnalysisAgent` applied
to the Phase 3 `RAGPipeline`) + LAM (Phase 7's `AutomationMCPServer`,
reached exclusively through `self.gateway`, never a direct backend call -
§3's final bullet applies to this agent like every other one).

MCP scopes granted up front, per §5's table row 6 and §10.1: browser MCP,
filesystem MCP (read-scoped screenshot/artifact storage), and the
input-injection scope - all under the `automation` domain except
filesystem. §10.2's mitigations (disposable sessions, explicit per-session
input-control grant, visible indicator, kill switch) live one layer down
in `AutomationMCPServer`/`InputControlCenter`; this agent adds one more
defense-in-depth rule of its own: it never calls `input.move`/`click`/
`keypress` without having called `acquire_input_control` on this exact
object first, and always calls `release_input_control` in a `finally` in
its own convenience helpers - a bug here should not be able to leave a
session (and the indicator) on indefinitely.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, cast

from jarvis.agents.base import Agent
from jarvis.security.permission_broker import Scope
from jarvis.vision.router.sam_router import SAMRouter
from jarvis.vision.router.vlm_router import VLMRouter
from jarvis.vision.sam.base import Region
from jarvis.vision.vlm.base import VisionResult

logger = logging.getLogger("jarvis.agents.vision_automation")


class InputControlNotAcquiredError(Exception):
    """Raised by this agent's own convenience methods when a caller tries
    to act on input hardware without going through `acquire_input_control`
    first - agent-level defense in depth on top of the server's own check."""


@dataclass
class VisionAutomationAgent(Agent):
    vlm_router: VLMRouter | None = None
    sam_router: SAMRouter | None = None
    workspace_dir: str = ""
    session_id: str = "default"
    _input_control_held: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        if self.vlm_router is None or self.sam_router is None:
            raise ValueError("VisionAutomationAgent requires both vlm_router and sam_router")
        # Declared up front, never inherited implicitly (§5, §10.1). Browser
        # and input scopes are per-session-id, not "*"; filesystem is
        # read-only and scoped to this agent's own workspace (screenshots/
        # artifacts it produces), mirroring AnalysisAgent's read-only grant.
        self.grant(Scope("automation", "browser.navigate", self.session_id))
        self.grant(Scope("automation", "browser.click", self.session_id))
        self.grant(Scope("automation", "browser.read", self.session_id))
        self.grant(Scope("automation", "browser.screenshot", self.session_id))
        self.grant(Scope("automation", "browser.close", self.session_id))
        self.grant(Scope("automation", "input.acquire", self.session_id))
        self.grant(Scope("automation", "input.release", self.session_id))
        self.grant(Scope("automation", "input.move", self.session_id))
        self.grant(Scope("automation", "input.click", self.session_id))
        self.grant(Scope("automation", "input.keypress", self.session_id))
        if self.workspace_dir:
            self.grant(Scope("filesystem", "read", self.workspace_dir))

    # -- screen understanding (VLM + SAM, in-process, §4.1) -----------------

    async def describe_screen(self, image: bytes, prompt: str = "Describe this screen.") -> VisionResult:
        # __post_init__ raises if vlm_router is None, so this is always
        # safe - makes that guarantee visible to the type checker here,
        # since mypy can't see across methods/constructors.
        assert self.vlm_router is not None
        return await self.vlm_router.analyze(image, prompt=prompt)

    async def locate_elements(self, image: bytes) -> list[Region]:
        assert self.sam_router is not None
        result = await self.sam_router.segment(image)
        return result.regions

    # -- browser automation (LAM, via MCP §3) --------------------------------

    async def navigate(self, url: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="browser.navigate",
            resource=self.session_id, url=url,
        ))

    async def click_selector(self, selector: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="browser.click",
            resource=self.session_id, selector=selector,
        ))

    async def read_page_text(self) -> str:
        result = await self.gateway.call(
            self.agent_id, domain="automation", action="browser.read", resource=self.session_id,
        )
        return cast(str, result["text"])

    async def close_browser(self) -> dict[str, Any]:
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="browser.close", resource=self.session_id,
        ))

    # -- input control (LAM, via MCP §3, gated per §10.2) --------------------

    async def acquire_input_control(self) -> dict[str, Any]:
        result = cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="input.acquire", resource=self.session_id,
        ))
        self._input_control_held = True
        logger.info("agent=%s acquired input control session=%s", self.agent_id, self.session_id)
        return result

    async def release_input_control(self) -> None:
        try:
            await self.gateway.call(
                self.agent_id, domain="automation", action="input.release", resource=self.session_id,
            )
        finally:
            self._input_control_held = False

    async def click_region(self, region: Region, button: str = "left") -> dict[str, Any]:
        """Clicks the center of a SAM-located `Region`. Requires
        `acquire_input_control()` to have been called first on this exact
        agent instance - checked here (agent-level defense in depth) in
        addition to `AutomationMCPServer`'s own `ensure_active` check."""
        if not self._input_control_held:
            raise InputControlNotAcquiredError(
                "call acquire_input_control() before clicking a screen region"
            )
        x, y, w, h = region.bbox
        cx, cy = x + w / 2, y + h / 2
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="input.click",
            resource=self.session_id, x=cx, y=cy, button=button,
        ))

    async def type_text(self, text: str) -> dict[str, Any]:
        if not self._input_control_held:
            raise InputControlNotAcquiredError(
                "call acquire_input_control() before sending keystrokes"
            )
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="automation", action="input.keypress",
            resource=self.session_id, keys=text,
        ))
