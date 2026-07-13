# JARVIS-AI-OS - Docker packaging (Master Prompt §17, Phase 17)
#
# Per §3.1, this stays a single well-modularized service in one container
# - packaging is not the §3.2 device/backend-split trigger, and building
# one here would be exactly the speculative-infrastructure mistake §0.9
# warns against. Per §0.8, the Rust `hotpath` BM25 extension is NOT built
# here: it is an optional, profiling-triggered accelerator (see
# `jarvis/rag/_hotpath_bridge.py`) that the pure-Python fallback path
# already covers with tests, so a Rust toolchain is not a base requirement
# of running this image. Add a multi-stage Rust build the day the native
# extension itself is added to `dependencies` (it isn't).
FROM python:3.11-slim AS base

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 jarvis
WORKDIR /app

COPY pyproject.toml ./
COPY jarvis ./jarvis

RUN pip install --no-cache-dir ".[image]"

RUN mkdir -p /data && chown -R jarvis:jarvis /app /data
USER jarvis

VOLUME ["/data"]

ENV JARVIS_UI_HOST=0.0.0.0
ENV JARVIS_UI_PORT=8080
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["jarvis", "healthcheck", "--data-dir", "/data"] || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["jarvis", "run", "--data-dir", "/data"]

# Phase 31 - HUD frontend build stage
FROM node:20-slim AS hud-build
WORKDIR /hud
COPY jarvis/ui/hud/package.json jarvis/ui/hud/package-lock.json* ./
COPY jarvis/ui/hud/tsconfig*.json ./
COPY jarvis/ui/hud/vite.config.ts ./
COPY jarvis/ui/hud/tailwind.config.js ./
COPY jarvis/ui/hud/postcss.config.js ./
COPY jarvis/ui/hud/public ./public
COPY jarvis/ui/hud/src ./src
RUN npm install && npm run build

# Final stage - copy HUD build output into Python image
FROM base AS final
COPY --from=hud-build /hud/dist /app/jarvis/ui/hud/dist
