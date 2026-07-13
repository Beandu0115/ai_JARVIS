"""Observability (Master Prompt §22, Phase 13) — metrics, structured
logging, health checks, and crash/error visibility. See §22 for the
design writeup: every piece here is a thin, in-process layer over
facilities the codebase already has (the `logging` module, plain
dataclasses) rather than a new dependency, per §0.9 — Prometheus/OTel
style exporters are a real trigger-condition addition (§0.9), not a
day-one requirement for a single-process, single-user system.
"""
