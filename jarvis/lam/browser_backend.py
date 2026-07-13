"""
Browser automation backend (Master Prompt §3, §4.1's LAM class, Phase 7).

Same seam shape as every hybrid provider in this codebase (CloudModelProvider
/ LocalModelProvider, Cloud/Local VLM, Cloud/Local SAM): a `Protocol` the
`BrowserMCPServer` talks to, and a zero-dependency placeholder
(`NullBrowserBackend`) that never touches a real browser but behaves like a
real one would - never a silent stand-in for success. Swap in a real
Playwright-backed implementation behind this same interface later without
touching the MCP server or agent above it.

§10.2 wants LAM actions run in something disposable. There is no real
container/VM runtime available to this backend layer (same honest
limitation as the shell sandbox's namespace+rlimit vs. "real" container -
see `shell_server.py`'s docstring), so disposability is implemented at the
level this layer *can* guarantee: every browser "session" gets its own
fresh backend instance with its own isolated state, created on first use
and discarded (never reused) once closed - see `BrowserMCPServer` for where
that instance lifecycle lives.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class PageResult:
    url: str
    title: str
    text: str = ""


class BrowserBackend(Protocol):
    """One instance = one disposable browser session/context. Never shared
    across sessions - each session gets its own instance (§10.2)."""

    async def navigate(self, url: str) -> PageResult: ...
    async def click(self, selector: str) -> None: ...
    async def read_text(self) -> str: ...
    async def screenshot(self) -> bytes: ...
    async def close(self) -> None: ...


@dataclass
class NullBrowserBackend:
    """Zero-dependency placeholder - never opens a real browser. Tracks its
    own call history so tests/callers can prove isolation between
    sessions (two `NullBrowserBackend` instances never share `_history`),
    and always returns a real, non-empty, deterministic result rather than
    an empty stand-in for one (§0.2). Swap in a Playwright-backed
    implementation later behind the same `BrowserBackend` protocol."""

    session_id: str
    _current_url: str | None = field(default=None, repr=False)
    _closed: bool = field(default=False, repr=False)
    history: list[str] = field(default_factory=list, repr=False)

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"browser session '{self.session_id}' is already closed")

    async def navigate(self, url: str) -> PageResult:
        self._check_open()
        self._current_url = url
        self.history.append(f"navigate:{url}")
        return PageResult(
            url=url,
            title=f"(offline placeholder) {url}",
            text=f"[NullBrowserBackend session={self.session_id}] no real page fetched for {url}",
        )

    async def click(self, selector: str) -> None:
        self._check_open()
        if self._current_url is None:
            raise RuntimeError("cannot click before navigate()")
        self.history.append(f"click:{selector}")

    async def read_text(self) -> str:
        self._check_open()
        if self._current_url is None:
            raise RuntimeError("cannot read_text before navigate()")
        return f"[NullBrowserBackend session={self.session_id}] page text placeholder for {self._current_url}"

    async def screenshot(self) -> bytes:
        self._check_open()
        # A real, valid (if trivial) 1x1 PNG - never empty bytes standing
        # in for a "real" screenshot (§0.2).
        return bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
            "3de4000000017352474200aece1ce90000000774494d4507e50101ff9f8f0d"
            "6d0000000c4944415408d763f8ffff3f0005fe02fea1b3b3ac0000000049454e44ae426082"
        )

    async def close(self) -> None:
        self._closed = True
        self.history.append("close")
