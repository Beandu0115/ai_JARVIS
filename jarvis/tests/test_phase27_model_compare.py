"""
Phase 27 (§25): Model Compare tool.

Definition of Done this file proves: a forced single-model-failure test
shows that model's pane with a typed error while the other panes still
render successfully - one model's failure never blanks the whole
comparison (§0.2 applied to a multi-model fan-out, same principle as the
Planner's one-failing-subtask rule in §6).
"""
from __future__ import annotations

import pytest

from jarvis.models.compare import ComparePane, ModelCompareTool, blind_label
from jarvis.models.providers.base import ModelResponse
from jarvis.models.router.model_router import ModelRouter


class FakeProvider:
    def __init__(self, name: str, tier: str = "cloud", text: str = "ok", raise_exc: Exception | None = None):
        self.name = name
        self.tier = tier
        self._text = text
        self._raise_exc = raise_exc
        self.calls = 0

    async def generate(self, prompt: str, **kwargs) -> ModelResponse:
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return ModelResponse(text=self._text, model_name=self.name, tier=self.tier)


def _router(*providers: FakeProvider) -> ModelRouter:
    router = ModelRouter(max_attempts=1)
    for p in providers:
        router.register(p)
    return router


# ---------------------------------------------------------------------------
# ModelCompareTool - no new model-calling logic, just fan-out + isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compare_all_healthy_models_returns_every_pane():
    router = _router(
        FakeProvider("model-a", text="a says hi"),
        FakeProvider("model-b", text="b says hi"),
    )
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello")
    by_model = {p.model: p for p in panes}
    assert by_model["model-a"].ok and by_model["model-a"].text == "a says hi"
    assert by_model["model-b"].ok and by_model["model-b"].text == "b says hi"


@pytest.mark.asyncio
async def test_one_model_failing_never_blanks_the_others():
    router = _router(
        FakeProvider("healthy-model", text="I'm fine"),
        FakeProvider("broken-model", raise_exc=RuntimeError("connection reset")),
    )
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello")
    by_model = {p.model: p for p in panes}

    assert by_model["healthy-model"].ok is True
    assert by_model["healthy-model"].text == "I'm fine"

    assert by_model["broken-model"].ok is False
    assert by_model["broken-model"].text is None
    assert by_model["broken-model"].error  # typed, non-empty explanation


@pytest.mark.asyncio
async def test_compare_explicit_model_subset():
    router = _router(
        FakeProvider("model-a", text="a"),
        FakeProvider("model-b", text="b"),
        FakeProvider("model-c", text="c"),
    )
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello", models=["model-a", "model-c"])
    assert {p.model for p in panes} == {"model-a", "model-c"}


@pytest.mark.asyncio
async def test_compare_unknown_model_name_is_typed_pane_error_not_a_crash():
    router = _router(FakeProvider("model-a", text="a"))
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello", models=["model-a", "does-not-exist"])
    by_model = {p.model: p for p in panes}
    assert by_model["model-a"].ok is True
    assert by_model["does-not-exist"].ok is False
    assert by_model["does-not-exist"].error


@pytest.mark.asyncio
async def test_compare_with_no_registered_models_returns_empty_not_a_crash():
    router = ModelRouter()
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello")
    assert panes == []


@pytest.mark.asyncio
async def test_compare_defaults_to_every_registered_model():
    router = _router(FakeProvider("model-a"), FakeProvider("model-b"), FakeProvider("model-c"))
    tool = ModelCompareTool(router)
    panes = await tool.compare("hello")
    assert {p.model for p in panes} == {"model-a", "model-b", "model-c"}


# ---------------------------------------------------------------------------
# blind_label - names hidden, results (including failures) still shown
# ---------------------------------------------------------------------------


def test_blind_label_hides_real_model_names():
    panes = [
        ComparePane(model="gpt-real-name", ok=True, text="hi"),
        ComparePane(model="claude-real-name", ok=True, text="hello"),
    ]
    blind_panes, reveal_map = blind_label(panes)
    rendered = str(blind_panes)
    assert "gpt-real-name" not in rendered
    assert "claude-real-name" not in rendered
    assert {p["label"] for p in blind_panes} == {"Model A", "Model B"}


def test_blind_label_reveal_map_recovers_real_names():
    panes = [ComparePane(model="real-1", ok=True, text="hi"), ComparePane(model="real-2", ok=True, text="hey")]
    blind_panes, reveal_map = blind_label(panes)
    recovered = {reveal_map[p["label"]] for p in blind_panes}
    assert recovered == {"real-1", "real-2"}


def test_blind_label_still_shows_failed_pane_error_text():
    panes = [ComparePane(model="broken", ok=False, error="connection reset")]
    blind_panes, _ = blind_label(panes)
    assert blind_panes[0]["ok"] is False
    assert blind_panes[0]["error"] == "connection reset"


def test_blind_label_preserves_pane_count():
    panes = [ComparePane(model=f"m{i}", ok=True, text=str(i)) for i in range(5)]
    blind_panes, reveal_map = blind_label(panes)
    assert len(blind_panes) == 5
    assert len(reveal_map) == 5
