"""
Phase 8 (Master Prompt §5.1, §14, §13): ConfirmationQueue.

This is the §14 trigger check Phase 8 is required to resolve: "a real
place for a human to see the draft and confirm it", not a stub. Tests
here prove both the in-memory workflow (submit/approve/reject, terminal
resolution) and the rendered-surface half (a real HTML file changes on
every state transition), same bar Phase 7 held `InputControlIndicator` to.
"""
from __future__ import annotations

import pytest

from jarvis.security.confirmation_queue import (
    ConfirmationAlreadyResolvedError,
    ConfirmationNotFoundError,
    ConfirmationQueue,
)


def _queue(tmp_path) -> ConfirmationQueue:
    return ConfirmationQueue(render_path=tmp_path / "pending.html")


def test_submit_creates_a_pending_record(tmp_path):
    queue = _queue(tmp_path)
    record = queue.submit(
        agent_id="agent.comms", channel="email", action="send_draft",
        summary="Email to a@example.com", payload={"to": "a@example.com", "draft_id": "d-1"},
    )
    assert record.status == "pending"
    assert record in queue.list_pending()


def test_approve_resolves_and_is_terminal(tmp_path):
    queue = _queue(tmp_path)
    record = queue.submit(
        agent_id="a", channel="messaging", action="send",
        summary="msg", payload={"channel_id": "#general", "text": "hi"},
    )
    approved = queue.approve(record.id)
    assert approved.status == "approved"
    assert approved.resolved_at is not None
    assert record.id not in [p.id for p in queue.list_pending()]

    # Resolution is terminal - approving twice is a loud error, not a no-op.
    with pytest.raises(ConfirmationAlreadyResolvedError):
        queue.approve(record.id)


def test_reject_resolves_with_a_note_and_is_terminal(tmp_path):
    queue = _queue(tmp_path)
    record = queue.submit(
        agent_id="a", channel="email", action="send_draft",
        summary="Email to b@example.com", payload={"to": "b@example.com", "draft_id": "d-2"},
    )
    rejected = queue.reject(record.id, note="wrong recipient")
    assert rejected.status == "rejected"
    assert rejected.resolution_note == "wrong recipient"

    with pytest.raises(ConfirmationAlreadyResolvedError):
        queue.reject(record.id)


def test_unknown_pending_id_raises_not_found(tmp_path):
    queue = _queue(tmp_path)
    with pytest.raises(ConfirmationNotFoundError):
        queue.approve("does-not-exist")
    with pytest.raises(ConfirmationNotFoundError):
        queue.reject("does-not-exist")


def test_render_writes_real_file_and_updates_on_every_change(tmp_path):
    render_path = tmp_path / "pending.html"
    queue = ConfirmationQueue(render_path=render_path)

    # Constructed with nothing pending - file exists and says so.
    assert render_path.exists()
    empty_html = render_path.read_text(encoding="utf-8")
    assert "No actions awaiting confirmation" in empty_html

    record = queue.submit(
        agent_id="a", channel="email", action="send_draft",
        summary="Email to c@example.com: 'Q3 numbers'", payload={"to": "c@example.com", "draft_id": "d-3"},
    )
    with_pending_html = render_path.read_text(encoding="utf-8")
    assert "c@example.com" in with_pending_html
    assert record.id in with_pending_html

    queue.approve(record.id)
    after_approve_html = render_path.read_text(encoding="utf-8")
    assert "No actions awaiting confirmation" in after_approve_html
    assert record.id not in after_approve_html


def test_list_all_includes_resolved_actions(tmp_path):
    queue = _queue(tmp_path)
    r1 = queue.submit(agent_id="a", channel="email", action="send_draft", summary="x", payload={})
    r2 = queue.submit(agent_id="a", channel="messaging", action="send", summary="y", payload={})
    queue.approve(r1.id)
    queue.reject(r2.id)
    all_ids = {p.id for p in queue.list_all()}
    assert all_ids == {r1.id, r2.id}
    assert queue.list_pending() == []
