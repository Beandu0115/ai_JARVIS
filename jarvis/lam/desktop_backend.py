"""
Desktop input-injection backend (Master Prompt §4.1's LAM class, §10.2,
Phase 7).

This is the single most sensitive capability in the whole system per
§10.2 #2: real keystrokes/clicks on a real machine. Everything upstream of
this file (`InputControlCenter`, `AutomationMCPServer`) exists to gate
*whether* a call here is ever allowed to happen; this file only decides
*how* an already-authorized action is carried out.

Same hybrid-provider seam as `browser_backend.py`: a `Protocol` plus a
zero-dependency `NullDesktopBackend` placeholder. Unlike the browser
backend, there is no offline-but-functional equivalent worth building
today - this sandbox has no real display or input device to drive, and
"fake but works" (à la `LocalWhisperProvider`'s real silent WAV) has no
honest equivalent for hardware input. `NullDesktopBackend` therefore never
pretends to move a real mouse or press a real key; it only records what
*would* have been requested (`history`), so the surrounding session/
kill-switch/indicator machinery in this phase can be built and tested
without granting this codebase actual control of a machine. Swap in a
pyautogui/xdotool-backed implementation behind this same protocol once
there's a real device to target - none of the calling code changes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


class DesktopBackend(Protocol):
    async def move(self, x: int, y: int) -> None: ...
    async def click(self, x: int, y: int, button: str = "left") -> None: ...
    async def keypress(self, keys: str) -> None: ...


@dataclass
class NullDesktopBackend:
    """Records every requested action instead of driving real hardware -
    see module docstring for why this is the honest choice here rather
    than a fake-success placeholder. `history` is per-instance, so a fresh
    session never inherits another session's action log."""

    history: list[tuple[str, ...]] = field(default_factory=list, repr=False)

    async def move(self, x: int, y: int) -> None:
        self.history.append(("move", str(x), str(y)))

    async def click(self, x: int, y: int, button: str = "left") -> None:
        self.history.append(("click", str(x), str(y), button))

    async def keypress(self, keys: str) -> None:
        self.history.append(("keypress", keys))
