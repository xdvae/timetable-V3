"""Root entrypoint so `gunicorn app:app` (Render's default start command)
serves the real Flask app in backend/app.py."""
from backend.app import app  # noqa: F401
