#!/usr/bin/env bash
# UniSchedule offline (Linux/macOS): ./start_offline.sh
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -c "import flask, ortools, dotenv" 2>/dev/null || .venv/bin/python -m pip install -r requirements.txt
exec .venv/bin/python run_local.py
