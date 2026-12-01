"""Gunicorn settings, auto-loaded from the working directory.

Render's start command is a bare `gunicorn app:app`, which would otherwise
use gunicorn's defaults: one sync worker and a 30s timeout — the CP-SAT
solve alone takes up to SOLVER_TIME_LIMIT (30s), so every generation was
killed mid-run. Threads also let the status/polling endpoints answer while
a solve is in progress.
"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5050')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info")
# No preload_app: the app opens DB connections at import (create_all), and
# pooled connections must never be shared across forked workers.
preload_app = False
