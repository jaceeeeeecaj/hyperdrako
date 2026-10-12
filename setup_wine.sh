#!/usr/bin/env bash
# Compatibility shim: the setup logic now lives in ko1_setup.py (plain Python, runs on Linux, Windows or Wine).
# Kept so build_offline.sh and old instructions keep working.   ./setup_wine.sh [--force]
set -euo pipefail
cd "$(dirname "$0")"
exec python3 ko1_setup.py "$@"
