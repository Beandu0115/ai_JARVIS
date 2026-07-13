"""
Deep-Research report pipeline (Master Prompt §21, Phase 13).

The Research Agent (§5 table row 3, `jarvis/agents/research.py`) already
does retrieval + synthesis via `research()`. This module is deliberately
*only* a rendering layer on top of that - it adds no new retrieval
capability - that turns an already-produced `ResearchResult` into a
standalone, saved report artifact (Markdown or HTML) a person can open,
share, or archive outside the chat session.

The one rule that matters (§0.2 applied to citations): a report may only
ever cite a source that is actually present in `ResearchResult.sources`.
There is structurally no code path here that invents, guesses, or
back-fills a citation - every `<source>` line in the output is a direct
render of one dict already returned by a real search call. If a
sub-query failed, that failure is rendered too (as a visible caveat), not
hidden.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from jarvis.agents.research import ResearchResult


class ReportGenerationError(Exception):
    """Raised when a report cannot be written - never a silently-skipped save."""


@dataclass
class ReportResult:
    path: Path
    title: str
    source_count: int
    error_count: int


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "untitled-report"


def _render_markdown(result: ResearchResult, title: str, generated_at: float) -> str:
    lines = [f"# {title}", "", f"*Generated {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(generated_at))}*", ""]
    lines.append(f"**Queries:** {result.query}")
    lines.append("")
    if not result.sources:
        lines.append("_No sources were retrieved for this report._")
    else:
        lines.append(f"## Sources ({len(result.sources)})")
        lines.append("")
        for i, source in enumerate(result.sources, start=1):
            src_title = source.get("title") or source.get("url") or f"Source {i}"
            url = source.get("url", "")
            snippet = source.get("snippet", "")
            lines.append(f"{i}. **{src_title}**" + (f" - {url}" if url else ""))
            if snippet:
                lines.append(f"   > {snippet}")
    if result.errors:
        lines.append("")
        lines.append("## Sub-query failures")
        lines.append("")
        lines.append(
            "The following sub-queries failed and are excluded from the sources above "
            "(never silently dropped, §0.2):"
        )
        for err in result.errors:
            lines.append(f"- {err}")
    return "\n".join(lines) + "\n"


def _render_html(result: ResearchResult, title: str, generated_at: float) -> str:
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        f"<title>{escape(title)}</title></head><body>",
        f"<h1>{escape(title)}</h1>",
        f"<p><em>Generated {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(generated_at))}</em></p>",
        f"<p><strong>Queries:</strong> {escape(result.query)}</p>",
    ]
    if not result.sources:
        parts.append("<p><em>No sources were retrieved for this report.</em></p>")
    else:
        parts.append(f"<h2>Sources ({len(result.sources)})</h2><ol>")
        for source in result.sources:
            src_title = escape(str(source.get("title") or source.get("url") or "Source"))
            url = source.get("url", "")
            snippet = escape(str(source.get("snippet", "")))
            link = f" - <a href='{escape(url)}'>{escape(url)}</a>" if url else ""
            parts.append(f"<li><strong>{src_title}</strong>{link}<br><blockquote>{snippet}</blockquote></li>")
        parts.append("</ol>")
    if result.errors:
        parts.append("<h2>Sub-query failures</h2><ul>")
        for err in result.errors:
            parts.append(f"<li>{escape(err)}</li>")
        parts.append("</ul>")
    parts.append("</body></html>")
    return "".join(parts)


_RENDERERS: dict[str, Any] = {"markdown": (_render_markdown, "md"), "html": (_render_html, "html")}


def render_research_report(
    result: ResearchResult,
    *,
    title: str,
    output_dir: str | Path,
    fmt: str = "markdown",
    now: float | None = None,
) -> ReportResult:
    """Renders `result` to a standalone report file under `output_dir`.

    Raises `ReportGenerationError` for an unsupported format or a real I/O
    failure - never silently skips the write and returns a fabricated path.
    """
    if fmt not in _RENDERERS:
        raise ReportGenerationError(f"unsupported report format '{fmt}' (known: {list(_RENDERERS)})")

    renderer, extension = _RENDERERS[fmt]
    generated_at = now if now is not None else time.time()
    content = renderer(result, title, generated_at)

    output_dir = Path(output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(generated_at))
        report_path = output_dir / f"{_slugify(title)}-{timestamp}.{extension}"
        tmp_path = report_path.with_suffix(report_path.suffix + ".tmp")
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(report_path)
    except OSError as exc:
        raise ReportGenerationError(f"failed to write report to {output_dir}: {exc}") from exc

    return ReportResult(
        path=report_path,
        title=title,
        source_count=len(result.sources),
        error_count=len(result.errors),
    )
