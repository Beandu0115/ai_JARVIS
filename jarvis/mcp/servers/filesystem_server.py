"""
Filesystem MCP server (Master Prompt §3, Phase 1's first MCP server).

Deliberately the FIRST MCP server, per §0.6 - MCP is built in from the
start, not retrofitted after N agents already exist.

This server does its OWN directory-scope check in addition to the gateway's
permission-broker check, so a bug in one layer doesn't silently become a
full bypass (defense in depth, not defense-instead-of).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


class FilesystemAccessError(Exception):
    pass


class FilesystemMCPServer:
    domain = "filesystem"

    def __init__(self, allowed_roots: list[str]):
        self._allowed_roots = [Path(r).resolve() for r in allowed_roots]

    def _check_scope(self, path: Path) -> None:
        resolved = path.resolve()
        for root in self._allowed_roots:
            if resolved == root or root in resolved.parents:
                return
        raise FilesystemAccessError(
            f"path '{resolved}' is outside allowed roots {self._allowed_roots}"
        )

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any:
        path = Path(resource)
        self._check_scope(path)

        if action == "read":
            if not path.exists():
                raise FilesystemAccessError(f"'{path}' does not exist")
            return path.read_text(encoding="utf-8")

        if action == "write":
            content = kwargs.get("content", "")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return {"bytes_written": len(content)}

        if action == "list":
            if not path.is_dir():
                raise FilesystemAccessError(f"'{path}' is not a directory")
            return [str(p) for p in path.iterdir()]

        if action == "delete":
            if path.is_file():
                path.unlink()
                return {"deleted": str(path)}
            raise FilesystemAccessError(f"'{path}' is not a deletable file")

        raise FilesystemAccessError(f"unsupported action '{action}'")
