"""
Documents MCP server (Master Prompt §21, Phase 14).

AI-assisted co-editing of Markdown/text documents. Deliberately mirrors
`FilesystemMCPServer`'s scope-check pattern exactly (§14's own spec: "a
DocumentsMCPServer... mirrors FilesystemMCPServer's scope-check
pattern") - same defense-in-depth reasoning: this server does its own
path/extension check in addition to the gateway's permission-broker
check, so a bug in one layer doesn't silently become a full bypass.

The one thing this server adds beyond plain filesystem read/write is an
`append` action (co-editing a doc incrementally without the caller
re-sending the whole file) and an extension allowlist - a Documents
server for markdown/text co-editing has no business writing arbitrary
binary files, so `.md`/`.txt`/`.markdown` is enforced structurally, not
just documented.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

_ALLOWED_SUFFIXES = {".md", ".markdown", ".txt"}


class DocumentsAccessError(Exception):
    pass


class DocumentsMCPServer:
    domain = "documents"

    def __init__(self, allowed_roots: list[str]):
        self._allowed_roots = [Path(r).resolve() for r in allowed_roots]

    def _check_scope(self, path: Path) -> None:
        resolved = path.resolve()
        for root in self._allowed_roots:
            if resolved == root or root in resolved.parents:
                return
        raise DocumentsAccessError(
            f"path '{resolved}' is outside allowed roots {self._allowed_roots}"
        )

    def _check_extension(self, path: Path) -> None:
        if path.suffix.lower() not in _ALLOWED_SUFFIXES:
            raise DocumentsAccessError(
                f"'{path}' has an unsupported extension for document co-editing "
                f"(allowed: {sorted(_ALLOWED_SUFFIXES)})"
            )

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any:
        path = Path(resource)
        self._check_scope(path)

        if action == "read":
            self._check_extension(path)
            if not path.exists():
                raise DocumentsAccessError(f"'{path}' does not exist")
            return path.read_text(encoding="utf-8")

        if action == "write":
            self._check_extension(path)
            content = kwargs.get("content", "")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return {"bytes_written": len(content)}

        if action == "append":
            self._check_extension(path)
            addition = kwargs.get("content", "")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(addition)
            return {"bytes_appended": len(addition)}

        if action == "list":
            if not path.is_dir():
                raise DocumentsAccessError(f"'{path}' is not a directory")
            return [str(p) for p in path.iterdir() if p.suffix.lower() in _ALLOWED_SUFFIXES]

        if action == "delete":
            self._check_extension(path)
            if path.is_file():
                path.unlink()
                return {"deleted": str(path)}
            raise DocumentsAccessError(f"'{path}' is not a deletable document")

        raise DocumentsAccessError(f"unsupported action '{action}'")
