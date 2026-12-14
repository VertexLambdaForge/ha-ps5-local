#!/usr/bin/env bash
# Run every check locally. Library tests need real loopback sockets (plain venv); the
# integration tests run in the Home Assistant venv, whose pytest plugin blocks sockets.
#   python3 -m venv .venv    && .venv/bin/pip install -e '.[dev]' mypy
#   python3 -m venv .venv-ha && .venv-ha/bin/pip install pytest-homeassistant-custom-component==0.13.375 ruff==0.17.6 mypy
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/sync_lib.py --check
.venv-ha/bin/ruff check .
.venv-ha/bin/ruff format --check .
.venv/bin/mypy --strict src
.venv-ha/bin/mypy --strict custom_components/ps5_local
.venv/bin/pytest -q tests/lib
.venv-ha/bin/pytest -q tests/integration -p no:cacheprovider
