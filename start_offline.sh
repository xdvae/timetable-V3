#!/usr/bin/env bash
# UniSchedule offline (Linux/macOS): ./start_offline.sh
set -e
cd "$(dirname "$0")"
[ -x .venv-offline/bin/python ] || python3 -m venv .venv-offline
.venv-offline/bin/python -c "import flask, ortools, dotenv" 2>/dev/null || .venv-offline/bin/python -m pip install -r requirements.txt
exec .venv-offline/bin/python run_local.py
