"""
Browser/automation MCP server (Master Prompt §3, §10.2, Phase 7).

Wraps LAM's browser control (§3: "Browser/automation MCP server (wraps
LAM's browser control)") and, per §10.2 #2, the Vision/Automation Agent's
desktop input-injection actions - grouped in one server because §10.2
treats "LAM / Vision-Automation Agent" as a single risk category with one
set of mitigations (disposable sessions, explicit per-session grant,
visible indicator, kill switch), not two.

Two action families, both scoped by `resource` (a caller-chosen session
id, checked by the permission broker exactly like a filesystem path or a
shell cwd - see `Scope.matches`):

  - `browser.*` - navigate/click/read/screenshot/close. Each `resource`
    gets its own fresh, disposable `BrowserBackend` instance (§10.2 -
    "disposable containers"; honestly namespace-only here, not a real
    container, same caveat as `shell_server.py`), created on first use and
    thrown away on `browser.close` - never reused across sessions.
  - `input.*` - acquire/release/move/click/keypress. A broker grant alone
    is never enough to move a mouse: `input.acquire` is the "explicit
    per-session grant" §10.2 demands *in addition to* the scope check, and
    every subsequent `input.*` call re-checks both the kill switch and
    that a session is actually active (`InputControlCenter.ensure_active`)
    - not just once at acquire time (§0.2 applied to security state: a
    session that silently keeps working after a kill-switch trip is a
    silent failure of the exact guarantee that matters most here).
"""
from __future__ import annotations

import logging
from typing import Any

from jarvis.lam.browser_backend import BrowserBackend, NullBrowserBackend
from jarvis.lam.desktop_backend import DesktopBackend, NullDesktopBackend
from jarvis.lam.input_control import InputControlCenter, NoActiveInputSessionError
from jarvis.security.kill_switch import KillSwitchEngaged

logger = logging.getLogger("jarvis.mcp.servers.automation")

_BROWSER_ACTIONS = {"browser.navigate", "browser.click", "browser.read", "browser.screenshot", "browser.close"}
_INPUT_ACTIONS = {"input.acquire", "input.release", "input.move", "input.click", "input.keypress"}


class AutomationViolationError(Exception):
    """Raised for a call that passed the broker's scope check but breaks a
    static rule of this server itself (unknown action, input action with
    no active session) - distinct from `KillSwitchEngaged` so callers/tests
    can tell "never set up right" apart from "was stopped on purpose"."""


class AutomationExecutionError(Exception):
    """The action was valid and authorized but the backend call itself failed."""


class AutomationMCPServer:
    domain = "automation"

    def __init__(
        self,
        input_control: InputControlCenter,
        *,
        browser_backend_factory: type[BrowserBackend] = NullBrowserBackend,
        desktop_backend_factory: type[DesktopBackend] = NullDesktopBackend,
    ):
        self._input_control = input_control
        self._browser_backend_factory = browser_backend_factory
        self._desktop_backend_factory = desktop_backend_factory
        self._browser_sessions: dict[str, BrowserBackend] = {}
        # One desktop backend per resource too - never shared state between
        # unrelated input-control sessions, same disposability rule as
        # browser sessions.
        self._desktop_sessions: dict[str, DesktopBackend] = {}

    def _browser_for(self, resource: str) -> BrowserBackend:
        backend = self._browser_sessions.get(resource)
        if backend is None:
            backend = self._browser_backend_factory(session_id=resource)  # type: ignore[call-arg]
            self._browser_sessions[resource] = backend
            logger.info("automation: new disposable browser session resource=%s", resource)
        return backend

    def _desktop_for(self, resource: str) -> DesktopBackend:
        backend = self._desktop_sessions.get(resource)
        if backend is None:
            backend = self._desktop_backend_factory()
            self._desktop_sessions[resource] = backend
        return backend

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action in _BROWSER_ACTIONS:
            return await self._call_browser(action, resource, **kwargs)
        if action in _INPUT_ACTIONS:
            return await self._call_input(action, resource, agent_id=agent_id, **kwargs)
        raise AutomationViolationError(
            f"unsupported automation action '{action}' "
            f"(known: {sorted(_BROWSER_ACTIONS | _INPUT_ACTIONS)})"
        )

    # -- browser.* -------------------------------------------------------

    async def _call_browser(self, action: str, resource: str, **kwargs: Any) -> Any:
        try:
            if action == "browser.navigate":
                url = kwargs.get("url")
                if not url:
                    raise AutomationViolationError("browser.navigate requires 'url'")
                result = await self._browser_for(resource).navigate(url)
                return {"url": result.url, "title": result.title, "text": result.text}
            if action == "browser.click":
                selector = kwargs.get("selector")
                if not selector:
                    raise AutomationViolationError("browser.click requires 'selector'")
                await self._browser_for(resource).click(selector)
                return {"clicked": selector}
            if action == "browser.read":
                return {"text": await self._browser_for(resource).read_text()}
            if action == "browser.screenshot":
                return {"screenshot": await self._browser_for(resource).screenshot()}
            if action == "browser.close":
                backend = self._browser_sessions.pop(resource, None)
                if backend is not None:
                    await backend.close()
                return {"closed": resource}
        except AutomationViolationError:
            raise
        except Exception as exc:
            raise AutomationExecutionError(f"browser.{action} failed: {exc}") from exc

    # -- input.* -----------------------------------------------------------

    async def _call_input(self, action: str, resource: str, agent_id: str, **kwargs: Any) -> Any:
        if action == "input.acquire":
            session = self._input_control.acquire(agent_id, resource)
            return {"session_token": session.token, "resource": resource}

        if action == "input.release":
            self._input_control.release(resource)
            self._desktop_sessions.pop(resource, None)
            return {"released": resource}

        # Every remaining input.* action re-checks the kill switch AND that
        # a session is genuinely active - not just once at acquire time.
        try:
            self._input_control.ensure_active(agent_id, resource)
        except NoActiveInputSessionError:
            raise
        except KillSwitchEngaged:
            raise

        try:
            desktop = self._desktop_for(resource)
            if action == "input.move":
                await desktop.move(int(kwargs["x"]), int(kwargs["y"]))
                return {"moved_to": (kwargs["x"], kwargs["y"])}
            if action == "input.click":
                await desktop.click(int(kwargs["x"]), int(kwargs["y"]), kwargs.get("button", "left"))
                return {"clicked_at": (kwargs["x"], kwargs["y"])}
            if action == "input.keypress":
                keys = kwargs.get("keys")
                if not keys:
                    raise AutomationViolationError("input.keypress requires 'keys'")
                await desktop.keypress(keys)
                return {"pressed": keys}
        except AutomationViolationError:
            raise
        except (KeyError, ValueError) as exc:
            raise AutomationViolationError(f"input.{action} bad arguments: {exc}") from exc
        except Exception as exc:
            raise AutomationExecutionError(f"input.{action} failed: {exc}") from exc
