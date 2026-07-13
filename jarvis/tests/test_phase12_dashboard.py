"""
Phase 12 (Master Prompt §21) - dashboard memory/skills section.

Same live-state-only contract as every other §14 dashboard section
(Phase 11): renders honestly whether or not memory/skills are configured,
and reflects live counts, never a cached/fabricated snapshot.
"""
from __future__ import annotations

from jarvis.memory.skills import SkillsRegistry
from jarvis.memory.store import MemoryStore
from jarvis.rag.embeddings import HashingEmbedder
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.ui.dashboard import render_dashboard


def _base_kwargs(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


def test_dashboard_omits_memory_section_when_not_configured(tmp_path):
    html = render_dashboard(**_base_kwargs(tmp_path))
    assert "Memory &amp; skills" not in html


def test_dashboard_shows_live_memory_and_skill_counts(tmp_path):
    memory = MemoryStore(embedder=HashingEmbedder())
    memory.remember("fact one", kind="fact")
    memory.remember("fact two", kind="fact")

    skills = SkillsRegistry(embedder=HashingEmbedder())
    skills.register("do_thing", "does a thing", steps=["a"])

    html = render_dashboard(**_base_kwargs(tmp_path), memory=memory, skills=skills)
    assert "2 remembered fact(s)" in html
    assert "1 active skill(s), 1 version(s) total" in html

    memory.remember("fact three", kind="fact")
    html_after = render_dashboard(**_base_kwargs(tmp_path), memory=memory, skills=skills)
    assert "3 remembered fact(s)" in html_after  # never cached (§0.2 in the UI layer)
