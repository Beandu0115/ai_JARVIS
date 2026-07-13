"""
Model Cookbook (Master Prompt §21, Phase 15).

A read-only discovery surface over the existing hybrid model router
(§6/§4.1) - not new routing logic. It answers two questions a person
setting up JARVIS actually has: "what local models do I already have
installed?" and "given my hardware, which one should I default to?"

Discovery goes through Ollama's own REST API (`/api/tags`), never by
scraping a model-list webpage (§0.3 applies here exactly as it does to
search/email/calendar) - a forced "Ollama unreachable" call must produce
a visible typed error, never a silently empty model list (§0.2).

Hardware detection is stdlib-only (§0.9: no new dependency for something
`os`/`platform`/a `/proc/meminfo` read already answers) with a best-effort
NVIDIA GPU probe via `nvidia-smi` - its absence (no GPU, or no driver) is
a legitimate "no GPU detected" answer, not an error, since most machines
genuinely have none.

Phase 22 (§25) adds quantization-format awareness to fit scoring:
`InstalledModel.quant_format` is read from Ollama's own `details.format`/
`details.quantization_level` fields (real API data, §0.3 - never guessed)
when present, falling back to token-matching the model name for older
callers/tests that construct `InstalledModel` without a details payload.
`compute_fit_score` folds that format into the estimated runtime memory
footprint - two models of identical download size in different formats
(e.g. an FP16 checkpoint vs. a GGUF Q4 quantization) do not need the same
runtime memory, so they must not get the same fit score. This is additive
to `recommend()`'s existing name-based size heuristic, not a replacement
of it (§0.11) - `recommend()`'s behavior and signature are unchanged.
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import httpx

logger = logging.getLogger("jarvis.models.cookbook")

_DEFAULT_OLLAMA_URL = "http://localhost:11434"


class CookbookError(Exception):
    """Base for cookbook-surface failures."""


class OllamaUnavailableError(CookbookError):
    """Ollama is unreachable, returned a non-2xx response, or a malformed
    body - never silently degrades to an empty installed-models list."""


@dataclass
class InstalledModel:
    name: str
    size_bytes: int | None = None
    quant_format: str = "unknown"


@dataclass
class HardwareInfo:
    cpu_count: int
    total_ram_gb: float
    gpu_name: str | None = None


@dataclass
class ModelRecommendation:
    model_name: str | None
    reason: str


@dataclass
class FitScore:
    """Phase 22 (§25): quant-format-aware fit score for one installed
    model against detected hardware. `score` is `available_gb / required_gb`
    - >=1.0 means the model is expected to fit comfortably. This is a
    documented rough heuristic (§0.9), not a precision claim: a discovery
    aid for the cookbook UI, never load-bearing for anything that could
    cause real-world harm."""

    model_name: str
    quant_format: str
    estimated_runtime_gb: float
    available_gb: float
    score: float
    fits: bool


# Bytes-on-disk-per-billion-parameters is roughly proportional to how many
# bits each weight is stored in. This table is intentionally coarse -
# GGUF's k-quants (Q4_K_M etc.) vary within a band, so each canonical
# format maps to the middle of its typical range rather than an exact
# figure. The point of Phase 22 isn't bit-exact VRAM prediction, it's that
# two identically-sized files in different formats must not silently get
# treated as needing identical runtime memory (§25 Phase 22's Done when).
_FORMAT_RUNTIME_MULTIPLIER: dict[str, float] = {
    "fp32": 1.35,
    "fp16": 1.20,
    "bf16": 1.20,
    "fp8": 1.15,
    "gguf-q8": 1.10,
    "gguf-q6": 1.08,
    "gguf-q5": 1.05,
    "gguf-q4": 1.00,
    "gguf-q3": 0.95,
    "gguf-q2": 0.90,
    "awq": 1.00,
    "gptq": 1.00,
    "unknown": 1.20,  # unknown format - assume the unquantized worst case
}

_QUANT_NAME_TOKENS: tuple[tuple[str, str], ...] = (
    ("q2", "gguf-q2"),
    ("q3", "gguf-q3"),
    ("q4", "gguf-q4"),
    ("q5", "gguf-q5"),
    ("q6", "gguf-q6"),
    ("q8", "gguf-q8"),
    ("awq", "awq"),
    ("gptq", "gptq"),
    ("fp8", "fp8"),
    ("bf16", "bf16"),
    ("fp16", "fp16"),
    ("f16", "fp16"),
    ("fp32", "fp32"),
    ("f32", "fp32"),
)


def detect_quant_format(name: str, details: dict[str, Any] | None = None) -> str:
    """Prefers Ollama's own `details.quantization_level`/`details.format`
    (real API fields, §0.3 - `/api/tags` returns these directly, nothing
    here is scraped or guessed from a webpage) when present, falling back
    to token-matching the model name for callers/tests that construct
    `InstalledModel` without a details payload."""
    if details:
        level = str(details.get("quantization_level", "")).lower()
        fmt = str(details.get("format", "")).lower()
        for token, canonical in _QUANT_NAME_TOKENS:
            if token in level:
                return canonical
        if fmt == "gguf":
            return "gguf-q4"  # gguf with an unparseable level - the common default quant
        if fmt in ("safetensors", "pytorch"):
            return "fp16"

    lowered = name.lower()
    for token, canonical in _QUANT_NAME_TOKENS:
        if token in lowered:
            return canonical
    return "unknown"


def _estimated_runtime_gb(model: InstalledModel) -> float:
    if not model.size_bytes:
        return 0.0
    multiplier = _FORMAT_RUNTIME_MULTIPLIER.get(model.quant_format, _FORMAT_RUNTIME_MULTIPLIER["unknown"])
    return (model.size_bytes / 1e9) * multiplier


def compute_fit_score(model: InstalledModel, hardware: HardwareInfo) -> FitScore:
    """The quantization-format-aware half of Phase 22 (§25): fit-score
    output includes the quant format actually being scored, and two
    identically-sized models in different formats get different scores
    (§25 Phase 22's Done when) because `_estimated_runtime_gb` folds in
    each format's runtime-memory multiplier, not just raw file size."""
    required_gb = _estimated_runtime_gb(model)
    available_gb = hardware.total_ram_gb
    score = (available_gb / required_gb) if required_gb > 0 else 0.0
    return FitScore(
        model_name=model.name,
        quant_format=model.quant_format,
        estimated_runtime_gb=round(required_gb, 2),
        available_gb=available_gb,
        score=round(score, 3),
        fits=score >= 1.0,
    )


@dataclass
class CookbookReport:
    hardware: HardwareInfo
    installed_models: list[InstalledModel] = field(default_factory=list)
    recommendation: ModelRecommendation | None = None
    fit_scores: list[FitScore] = field(default_factory=list)


class HttpTransport(Protocol):
    """Same injectable-transport seam as every other real-API server in
    this codebase, so tests can force every failure mode without a real
    network call."""

    async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response: ...


class HttpxTransport:
    def __init__(self, timeout_s: float = 5.0):
        self._timeout_s = timeout_s

    async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.get(url, headers=headers)


class OllamaClient:
    """Thin wrapper over Ollama's own local REST API - never a scraped
    web page (§0.3)."""

    def __init__(self, base_url: str = _DEFAULT_OLLAMA_URL, transport: HttpTransport | None = None):
        self._base_url = base_url.rstrip("/")
        self._transport = transport or HttpxTransport()

    async def list_installed_models(self) -> list[InstalledModel]:
        try:
            response = await self._transport.get(f"{self._base_url}/api/tags", headers={})
        except httpx.HTTPError as exc:
            raise OllamaUnavailableError(f"could not reach Ollama at {self._base_url}: {exc}") from exc

        if response.status_code != 200:
            raise OllamaUnavailableError(
                f"Ollama returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            data = cast(dict[str, Any], response.json())
            models = data["models"]
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaUnavailableError(f"unexpected response body from Ollama: {exc}") from exc

        return [
            InstalledModel(
                name=m["name"],
                size_bytes=m.get("size"),
                quant_format=detect_quant_format(m["name"], m.get("details")),
            )
            for m in models
        ]


def _detect_total_ram_gb() -> float:
    """Best-effort, stdlib-only RAM detection via `/proc/meminfo` (Linux).
    Returns 0.0 (not an exception) when it can't be determined - hardware
    detection degrading to "unknown" is legitimate on an unsupported OS,
    unlike a real API call failing (§0.2's distinction between a genuine
    empty/unknown result and a swallowed error applies here too)."""
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return round(kb / (1024 * 1024), 1)
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def _detect_gpu_name() -> str | None:
    """Best-effort NVIDIA GPU probe. No `nvidia-smi` / no GPU is a
    legitimate `None`, not an error - most dev machines have none."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=3, check=True,
        )
        name = result.stdout.strip().splitlines()[0].strip() if result.stdout.strip() else ""
        return name or None
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired, IndexError):
        return None


def detect_hardware(cpu_count: int | None = None) -> HardwareInfo:
    import os

    return HardwareInfo(
        cpu_count=cpu_count if cpu_count is not None else (os.cpu_count() or 1),
        total_ram_gb=_detect_total_ram_gb(),
        gpu_name=_detect_gpu_name(),
    )


def recommend(installed_models: list[InstalledModel], hardware: HardwareInfo) -> ModelRecommendation:
    """No new routing logic (§21's own Definition of Done) - pure
    discovery UX over models the person already has installed, biased by
    detected RAM. An empty install list is a legitimate result (nothing
    to recommend yet), never raised as an error."""
    if not installed_models:
        return ModelRecommendation(
            model_name=None,
            reason="no local models installed - run `ollama pull <model>` to install one",
        )

    names = [m.name for m in installed_models]

    def _size_hint(name: str) -> float:
        lowered = name.lower()
        for token, score in (("70b", 70), ("34b", 34), ("13b", 13), ("8b", 8), ("7b", 7), ("3b", 3), ("1b", 1)):
            if token in lowered:
                return score
        return 0.0

    if hardware.total_ram_gb >= 32 or hardware.gpu_name:
        best = max(names, key=_size_hint)
        return ModelRecommendation(
            model_name=best,
            reason=(
                f"{hardware.total_ram_gb} GB RAM"
                + (f" and a detected GPU ({hardware.gpu_name})" if hardware.gpu_name else "")
                + f" can comfortably run the largest installed model ({best})"
            ),
        )

    smallest = min(names, key=_size_hint)
    return ModelRecommendation(
        model_name=smallest,
        reason=f"{hardware.total_ram_gb} GB RAM and no detected GPU - recommending the smallest installed model ({smallest})",
    )


async def build_cookbook_report(client: OllamaClient, hardware: HardwareInfo | None = None) -> CookbookReport:
    """The cookbook's one entrypoint: detect hardware, list installed
    models (raises `OllamaUnavailableError` straight through on failure -
    never swallowed into an empty list, §21's Definition of Done), and
    recommend one. Phase 22 (§25) additionally computes a quant-format-
    aware fit score per installed model."""
    hardware = hardware or detect_hardware()
    installed = await client.list_installed_models()
    recommendation = recommend(installed, hardware)
    fit_scores = [compute_fit_score(m, hardware) for m in installed]
    logger.info(
        "cookbook report built installed=%d recommendation=%s", len(installed), recommendation.model_name
    )
    return CookbookReport(
        hardware=hardware, installed_models=installed, recommendation=recommendation, fit_scores=fit_scores
    )
