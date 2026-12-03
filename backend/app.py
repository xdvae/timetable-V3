import os
import secrets
import sys
from dotenv import load_dotenv

# This module now lives in backend/, so the repository root is its parent
# directory. Ensure the root stays importable however the app is launched
# (gunicorn backend.app:app, python -m backend.app, or python backend/app.py).
_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_BACKEND_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

if not (
    os.environ.get("TESTING", "").strip().lower() in ("1", "true", "yes")
    or "pytest" in sys.modules
):
    load_dotenv()
    if os.path.isfile(os.path.join(_ROOT_DIR, ".env")):
        load_dotenv(os.path.join(_ROOT_DIR, ".env"))

from flask import Flask, jsonify, request, send_file, abort
from flask_login import LoginManager

from backend.models import db, init_db, Config, AdminUser
from backend.helpers import (_cfg_days_periods, cell_text_plain, get_view_classes,
                             view_title)
from backend import export as exp

SAMPLE_DIR = os.path.join(_BACKEND_DIR, "sample_data")
DIST_DIR = os.path.join(_ROOT_DIR, "frontend", "dist")


def _normalize_database_url(url: str) -> str:
    """Use psycopg v3 driver for PostgreSQL URLs (including Supabase Session Pooler)."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _is_offline() -> bool:
    return os.environ.get("OFFLINE", "").strip().lower() in ("1", "true", "yes")


def _is_testing_env() -> bool:
    flag = os.environ.get("TESTING", "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return "pytest" in sys.modules


def _is_supabase_url(url: str) -> bool:
    lower = (url or "").lower()
    return "supabase.co" in lower or "pooler.supabase.com" in lower


def init_admin_from_env(target_app=None):
    """Apply INSTITUTION_NAME on startup; seed legacy AdminUser only in test mode."""
    target_app = target_app or app
    with target_app.app_context():
        if target_app.config.get("TESTING", False) and AdminUser.query.count() == 0:
            username = os.environ.get("ADMIN_USERNAME", "admin")
            password = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(9)
            user = AdminUser(username=username)
            user.set_password(password)
            db.session.add(user)

        institution = os.environ.get("INSTITUTION_NAME")
        if institution:
            cfg = Config.query.first()
            if cfg:
                cfg.session_name = institution

        db.session.commit()


def _content_disposition(filename: str) -> str:
    """RFC 6266 header safe for non-ASCII titles (e.g. "Timetable — X").

    A raw UTF-8 filename makes gunicorn reject the whole response.
    """
    from urllib.parse import quote
    import unicodedata
    ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode("ascii")
    ascii_name = "".join(c if (c.isalnum() or c in "._-") else "_" for c in ascii_name)
    while "__" in ascii_name:
        ascii_name = ascii_name.replace("__", "_")
    ascii_name = ascii_name or "export"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def api_catchall_response():
    """JSON 404/405 for ``/api/*`` paths that reach the SPA catch-all."""
    from flask import current_app
    from werkzeug.exceptions import MethodNotAllowed, NotFound
    from backend import errors as error_contract
    path = request.path or ""
    try:
        current_app.url_map.bind_to_environ(request.environ).match(
            path, method="POST")
        exists_under_other_method = True
    except MethodNotAllowed as exc:
        exists_under_other_method = bool(
            set(exc.valid_methods or ()) - {"GET", "HEAD", "OPTIONS"})
    except NotFound:
        exists_under_other_method = False
    if exists_under_other_method:
        return error_contract.error_response(
            code=error_contract.METHOD_NOT_ALLOWED,
            message="Method not allowed.", status=405)
    abort(404)


def _auto_migrate(flask_app):
    """Apply pending database revisions on startup, so a deploy can never run
    new code against an old schema. Idempotent; an advisory lock makes
    concurrent workers/instances take turns."""
    from sqlalchemy import text
    from backend import migrate as _mig
    try:
        with flask_app.app_context():
            with db.engine.connect() as conn:
                conn.execute(text("SELECT pg_advisory_lock(726354)"))
                try:
                    _mig.cmd_upgrade(conn)
                finally:
                    conn.execute(text("SELECT pg_advisory_unlock(726354)"))
                    conn.commit()
    except Exception:  # never block startup; the error is in the log
        flask_app.logger.exception("automatic database migration failed")


def _auto_migrate_sqlite(path, flask_app):
    """Offline mode: bring an older local database file up to date."""
    import sqlite3
    from backend import migrate as _mig
    try:
        con = sqlite3.connect(path)
        try:
            _mig.cmd_upgrade(con)
        finally:
            con.close()
    except Exception:
        flask_app.logger.exception("local database upgrade failed")


def create_app(testing=None, database_url=None):
    """Application factory enforcing Supabase PostgreSQL outside of tests."""
    is_testing = _is_testing_env() if testing is None else bool(testing)
    raw_url = (
        database_url
        if database_url is not None
        else os.environ.get("DATABASE_URL", "")
    ).strip()

    if is_testing:
        if _is_supabase_url(raw_url):
            raise RuntimeError(
                "REFUSED: Automated tests (TESTING=True) must never connect "
                "to a Supabase database."
            )
        db_url = _normalize_database_url(raw_url) if raw_url else "sqlite:///:memory:"
    elif _is_offline():
        # Offline mode: everything on this computer — a SQLite file, no
        # Supabase, no login (one built-in local admin).
        # (DATABASE_URL from an online .env is ignored on purpose.)
        raw_url = os.environ.get("OFFLINE_DATABASE_URL", "").strip()
        if not raw_url:
            os.makedirs(os.path.join(_ROOT_DIR, "instance"), exist_ok=True)
            raw_url = "sqlite:///" + os.path.join(_ROOT_DIR, "instance", "unischedule.db")
        db_url = _normalize_database_url(raw_url)
    else:
        if not raw_url:
            raise RuntimeError(
                "DATABASE_URL is required. Local SQLite is disabled; set "
                "DATABASE_URL to your Supabase PostgreSQL connection string."
            )
        db_url = _normalize_database_url(raw_url)
        if db_url.startswith("sqlite") or not db_url.startswith("postgresql"):
            raise RuntimeError(
                "DATABASE_URL must be a PostgreSQL URL (postgresql:// or "
                "postgresql+psycopg://). SQLite is not supported in runtime mode."
            )

    flask_app = Flask(__name__)
    flask_app.config["TESTING"] = is_testing
    flask_app.config["SQLALCHEMY_DATABASE_URI"] = db_url
    if db_url.startswith("postgresql"):
        flask_app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_pre_ping": True,
            "pool_recycle": 300,
        }
    flask_app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    init_db(flask_app)
    flask_app.config["OFFLINE"] = bool(not is_testing and _is_offline())
    if db_url.startswith("postgresql") and os.environ.get("AUTO_MIGRATE", "1") != "0":
        _auto_migrate(flask_app)
    elif flask_app.config["OFFLINE"] and db_url.startswith("sqlite:///"):
        _auto_migrate_sqlite(db_url[len("sqlite:///"):], flask_app)

    lm = LoginManager()
    lm.init_app(flask_app)

    @lm.user_loader
    def load_user(user_id):
        if not flask_app.config.get("TESTING", False):
            return None
        return db.session.get(AdminUser, int(user_id))

    init_admin_from_env(flask_app)

    @flask_app.before_request
    def require_login():
        """Every backend route requires auth except login, OPTIONS, and static files."""
        if request.method == "OPTIONS":
            return ("", 204)
        allowed = {"static", "health_check", "root", "serve_react", "api.api_login", "auth.api_login"}
        if request.endpoint in allowed:
            return None
        from backend.auth import resolve_authenticated_user
        err = resolve_authenticated_user()
        if err is not None:
            if request.path.startswith("/api/") or request.headers.get("Authorization"):
                return err
            return lm.unauthorized()
        return None

    @flask_app.after_request
    def apply_cors_headers(response):
        """Allow configured frontend origins in split-origin deployments."""
        raw = os.environ.get("CORS_ORIGINS", "").strip()
        if not raw:
            return response
        origin = request.headers.get("Origin")
        allowed = {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}
        if origin and (origin.rstrip("/") in allowed or "*" in allowed):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Expose-Headers"] = "Content-Disposition"
            response.headers["Access-Control-Max-Age"] = "600"
        return response

    @flask_app.route("/import/sample/<kind>")
    def import_sample(kind):
        fname = {"rooms": "rooms_sample.csv", "workload": "workload_sample.csv"}.get(kind)
        if not fname:
            abort(404)
        path = os.path.join(SAMPLE_DIR, fname)
        return send_file(path, as_attachment=True, download_name=fname, mimetype="text/csv")

    @flask_app.route("/export/<view>/<int:obj_id>/<fmt>")
    def export_view(view, obj_id, fmt):
        cfg, days, periods = _cfg_days_periods()
        title = view_title(view, obj_id)
        base_name = title.replace(" ", "_")
        classes = get_view_classes(view, obj_id)
        grid = exp.build_grid(classes, days, periods, cell_text_plain)

        if fmt == "csv":
            data = exp.export_csv(grid, days, periods)
            return (data, 200, {
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": _content_disposition(f"{base_name}.csv"),
            })
        if fmt == "html":
            data = exp.export_html(grid, days, periods, title=title)
            return (data, 200, {"Content-Type": "text/html"})
        if fmt == "xlsx":
            buf = exp.export_xlsx(grid, days, periods, title=title)
            return send_file(buf, as_attachment=True, download_name=f"{base_name}.xlsx",
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        abort(404)

    @flask_app.route("/health", methods=["GET"])
    def health_check():
        """Unauthenticated health check endpoint for deployment probes."""
        return jsonify({"status": "ok", "service": "UniSchedule API"})

    @flask_app.route("/", methods=["GET"])
    def root():
        # Offline (and any install with a built website): the app itself.
        # Online API-only deploys keep answering the probe here.
        if flask_app.config.get("OFFLINE") and os.path.isfile(os.path.join(DIST_DIR, "index.html")):
            return send_file(os.path.join(DIST_DIR, "index.html"))
        return jsonify({"status": "ok", "service": "UniSchedule API"})

    @flask_app.route("/<path:path>", methods=["GET"])
    def serve_react(path):
        """Serve the React production build with SPA fallback."""
        if (request.path or "").startswith("/api/"):
            return api_catchall_response()
        if not os.path.isdir(DIST_DIR):
            abort(404)
        base = os.path.abspath(DIST_DIR)
        target = os.path.abspath(os.path.join(base, path))
        if path and target.startswith(base + os.sep) and os.path.isfile(target):
            return send_file(target)
        index = os.path.join(base, "index.html")
        if os.path.isfile(index):
            return send_file(index)
        abort(404)

    from backend.api_routes import init_api
    init_api(flask_app, lm)
    flask_app.login_manager = lm
    return flask_app


app = create_app()
login_manager = app.login_manager


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5050)
