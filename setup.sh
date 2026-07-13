#!/usr/bin/env bash
# JARVIS-AI-OS setup script (macOS / Linux)
#
# Creates a virtualenv, installs the project (+ dev/keyring/image extras),
# sets up .env, and runs the test suite to confirm everything works.
#
# Usage:
#   ./setup.sh                 full setup + run tests
#   ./setup.sh --skip-tests    full setup, skip running pytest
#   ./setup.sh --no-image      skip the optional Pillow ("image") extra
#   ./setup.sh --no-keyring    skip the optional keyring extra
#   ./setup.sh --with-rust     also build the optional Rust hotpath extension
#   ./setup.sh -h | --help     show this help
#
# Safe to re-run any time - it only ever touches ./.venv and ./.env.

set -euo pipefail

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; YELLOW=$'\033[0;33m'; BLUE=$'\033[0;34m'; NC=$'\033[0m'
info()  { printf "%s[*]%s %s\n" "$BLUE" "$NC" "$1"; }
ok()    { printf "%s[OK]%s %s\n" "$GREEN" "$NC" "$1"; }
warn()  { printf "%s[!]%s %s\n" "$YELLOW" "$NC" "$1"; }
fail()  { printf "%s[FAIL]%s %s\n" "$RED" "$NC" "$1"; exit 1; }

SKIP_TESTS=false
WITH_IMAGE=true
WITH_KEYRING=true
WITH_RUST=false

for arg in "$@"; do
  case "$arg" in
    --skip-tests) SKIP_TESTS=true ;;
    --no-image) WITH_IMAGE=false ;;
    --no-keyring) WITH_KEYRING=false ;;
    --with-rust) WITH_RUST=true ;;
    -h|--help)
      sed -n '2,17p' "$0"
      exit 0
      ;;
    *)
      warn "Unknown option: $arg (ignored)"
      ;;
  esac
done

# ---------------------------------------------------------------------------
# 1. Locate a usable Python (>= 3.11)
# ---------------------------------------------------------------------------
info "Looking for Python 3.11+ ..."

PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" - <<'EOF' >/dev/null 2>&1
import sys
sys.exit(0 if sys.version_info >= (3, 11) else 1)
EOF
    then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  fail "Could not find a Python 3.11+ interpreter on PATH. Install one from https://www.python.org/downloads/ (or via 'brew install python@3.12' / your Linux package manager) and re-run this script."
fi

PY_VERSION="$("$PYTHON_BIN" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
ok "Using $PYTHON_BIN (Python $PY_VERSION)"

# ---------------------------------------------------------------------------
# 2. Create / reuse the virtualenv
# ---------------------------------------------------------------------------
VENV_DIR="$SCRIPT_DIR/.venv"

if [ -d "$VENV_DIR" ]; then
  info "Reusing existing virtualenv at .venv"
else
  info "Creating virtualenv at .venv ..."
  "$PYTHON_BIN" -m venv "$VENV_DIR" || fail "Failed to create virtualenv. On Debian/Ubuntu you may need: sudo apt install python3-venv"
  ok "Virtualenv created"
fi

VENV_PY="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

if [ ! -x "$VENV_PY" ]; then
  fail "Virtualenv looks broken (no $VENV_PY). Delete .venv and re-run this script."
fi

# ---------------------------------------------------------------------------
# 3. Install the project
# ---------------------------------------------------------------------------
info "Upgrading pip ..."
"$VENV_PY" -m pip install --quiet --upgrade pip || fail "Failed to upgrade pip"

EXTRAS="dev"
$WITH_KEYRING && EXTRAS="${EXTRAS},keyring"
$WITH_IMAGE && EXTRAS="${EXTRAS},image"

info "Installing jarvis-ai-os in editable mode with extras: [$EXTRAS] ..."
if ! "$VENV_PIP" install --quiet -e ".[$EXTRAS]"; then
  fail "pip install failed. Check the error above - common causes: no internet access, or an outdated pip/setuptools (try deleting .venv and re-running this script)."
fi
ok "Package installed"

# ---------------------------------------------------------------------------
# 4. Optional: build the Rust hotpath extension
# ---------------------------------------------------------------------------
if $WITH_RUST; then
  if command -v cargo >/dev/null 2>&1; then
    info "Building optional Rust hotpath extension ..."
    if command -v maturin >/dev/null 2>&1 || "$VENV_PIP" show maturin >/dev/null 2>&1; then
      ( cd rust/hotpath && "$VENV_DIR/bin/maturin" develop --release ) \
        && ok "Rust hotpath extension built" \
        || warn "Rust hotpath build failed - continuing without it (this is a supported, fully-functional degraded mode)."
    else
      info "Installing maturin to build the extension ..."
      "$VENV_PIP" install --quiet maturin \
        && ( cd rust/hotpath && "$VENV_DIR/bin/maturin" develop --release ) \
        && ok "Rust hotpath extension built" \
        || warn "Rust hotpath build failed - continuing without it (this is a supported, fully-functional degraded mode)."
    fi
  else
    warn "--with-rust given but 'cargo' was not found on PATH - skipping (install Rust from https://rustup.rs if you want this). JARVIS runs fine without it."
  fi
fi

# ---------------------------------------------------------------------------
# 5. Set up .env
# ---------------------------------------------------------------------------
if [ -f ".env" ]; then
  info ".env already exists - leaving it untouched"
elif [ -f ".env.example" ]; then
  cp ".env.example" ".env"
  ok "Created .env from .env.example (all keys optional - edit later or run 'python -m jarvis setup')"
else
  warn "No .env.example found - skipping .env creation"
fi

# ---------------------------------------------------------------------------
# 6. Run the test suite
# ---------------------------------------------------------------------------
if $SKIP_TESTS; then
  warn "Skipping test suite (--skip-tests given)"
else
  info "Running test suite (this can take a minute) ..."
  if "$VENV_PY" -m pytest jarvis/tests -q; then
    ok "All tests passed"
  else
    fail "Tests failed - see output above. Re-run with './setup.sh --skip-tests' to skip this step, or paste the failure output back for help fixing it."
  fi
fi

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo
ok "Setup complete."
cat <<MSG

Next steps:
  1. Activate the virtualenv in new shells:
       source .venv/bin/activate
  2. (Optional) Configure API keys:
       python -m jarvis setup
  3. Run JARVIS:
       python -m jarvis run --cli
  4. Check health any time:
       python -m jarvis healthcheck

MSG
