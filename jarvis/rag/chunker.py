"""
Content-aware chunking (Master Prompt §6) - code vs. prose vs. tables get
split differently, not one fixed-size splitter for everything. Fixed-size
chunking mid-function or mid-table-row is exactly what makes retrieval
noisy; splitting on natural boundaries (functions/fences, table blocks,
paragraphs) keeps each chunk self-contained.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

_CODE_FENCE_RE = re.compile(r"^```")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")

_DEFAULT_MAX_CHARS = 1200


class ChunkType(str, Enum):
    CODE = "code"
    TABLE = "table"
    PROSE = "prose"


@dataclass
class Chunk:
    content: str
    source: str
    chunk_type: ChunkType
    index: int
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}#{self.index}"


def _split_blocks(text: str) -> list[tuple[ChunkType, str]]:
    """First pass: split the raw document into (type, raw_text) blocks along
    natural boundaries - fenced code blocks, contiguous table-row runs, and
    everything else as prose paragraphs."""
    lines = text.splitlines()
    blocks: list[tuple[ChunkType, str]] = []

    i = 0
    n = len(lines)
    prose_buf: list[str] = []
    table_buf: list[str] = []

    def flush_prose() -> None:
        if prose_buf:
            joined = "\n".join(prose_buf).strip()
            if joined:
                blocks.append((ChunkType.PROSE, joined))
            prose_buf.clear()

    def flush_table() -> None:
        if table_buf:
            blocks.append((ChunkType.TABLE, "\n".join(table_buf).strip()))
            table_buf.clear()

    while i < n:
        line = lines[i]

        if _CODE_FENCE_RE.match(line.strip()):
            flush_prose()
            flush_table()
            code_lines = [line]
            i += 1
            while i < n and not _CODE_FENCE_RE.match(lines[i].strip()):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                code_lines.append(lines[i])
                i += 1
            blocks.append((ChunkType.CODE, "\n".join(code_lines)))
            continue

        if _TABLE_ROW_RE.match(line):
            flush_prose()
            table_buf.append(line)
            i += 1
            continue

        flush_table()
        if line.strip() == "":
            flush_prose()
        else:
            prose_buf.append(line)
        i += 1

    flush_table()
    flush_prose()
    return blocks


def _split_long_prose(text: str, max_chars: int) -> list[str]:
    """Paragraph-aware sub-splitting for prose blocks that exceed max_chars -
    splits on paragraph boundaries first, only falling back to a hard cut if
    a single paragraph itself is longer than max_chars."""
    if len(text) <= max_chars:
        return [text]

    paragraphs = re.split(r"\n\s*\n", text)
    pieces: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) > max_chars and current:
            pieces.append(current)
            current = para
        else:
            current = candidate
        while len(current) > max_chars:
            pieces.append(current[:max_chars])
            current = current[max_chars:]
    if current:
        pieces.append(current)
    return pieces


def chunk_document(
    text: str, source: str, max_chars: int = _DEFAULT_MAX_CHARS
) -> list[Chunk]:
    """
    Split `text` into content-aware chunks.

    - Fenced code blocks are kept intact as single CODE chunks (splitting a
      function body mid-way is worse than one slightly larger chunk).
    - Contiguous markdown table rows become TABLE chunks.
    - Everything else is PROSE, paragraph-split and only sub-chunked past
      `max_chars` to avoid one giant blob.
    """
    if not text.strip():
        return []

    blocks = _split_blocks(text)
    chunks: list[Chunk] = []
    idx = 0
    for chunk_type, block_text in blocks:
        if chunk_type == ChunkType.PROSE:
            for piece in _split_long_prose(block_text, max_chars):
                chunks.append(Chunk(content=piece, source=source, chunk_type=chunk_type, index=idx))
                idx += 1
        else:
            chunks.append(Chunk(content=block_text, source=source, chunk_type=chunk_type, index=idx))
            idx += 1

    return chunks
