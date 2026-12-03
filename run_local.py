"""Run UniSchedule completely offline on this computer.

    python run_local.py

- No Supabase, no PostgreSQL, no login: data lives in instance/unischedule.db
- Builds the website the first time (needs Node.js), then serves website +
  backend together at http://127.0.0.1:5050 and opens your browser.

Options (environment variables):
    PORT=5050               web address port
    SOLVER_MAX_WORKERS=4    more CPU = faster/better timetables (≈350 MB each)
    SOLVER_TIME_LIMIT=120   seconds per generate run
"""
import os
import shutil
import subprocess
import sys
import threading
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.join(ROOT, "frontend")
DIST = os.path.join(FRONTEND, "dist", "index.html")


def newest_mtime(folder):
    latest = 0.0
    for base, _dirs, files in os.walk(folder):
        for f in files:
            latest = max(latest, os.path.getmtime(os.path.join(base, f)))
    return latest


def build_frontend():
    src = os.path.join(FRONTEND, "src")
    if os.path.isfile(DIST) and os.path.getmtime(DIST) >= newest_mtime(src):
        return
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        if os.path.isfile(DIST):
            print("! Node.js not found; using the existing website build.")
            return
        sys.exit("Node.js is needed once to build the website: install it from https://nodejs.org "
                 "and run this again.")
    env = dict(os.environ)
    # An offline build talks to this same server and never to Supabase.
    for k in ("VITE_SUPABASE_URL", "VITE_SUPABASE_PUBLISHABLE_KEY", "VITE_SUPABASE_ANON_KEY", "VITE_API_URL"):
        env[k] = ""
    print("Building the website (first run takes a minute)...")
    if not os.path.isdir(os.path.join(FRONTEND, "node_modules")):
        subprocess.run([npm, "ci"], cwd=FRONTEND, check=True, env=env)
    subprocess.run([npm, "run", "build"], cwd=FRONTEND, check=True, env=env)


def check_requirements():
    missing = []
    for mod in ("flask", "flask_sqlalchemy", "ortools", "dotenv", "openpyxl", "jwt"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        sys.exit(
            "\nMissing Python packages (" + ", ".join(missing) + ") for this Python:\n  "
            + sys.executable + "\n\nInstall them with:\n  " + f'"{sys.executable}" -m pip install -r requirements.txt'
            + "\n\n(Or on Windows just double-click start_offline.bat — it does everything.)\n")


def main():
    check_requirements()
    os.environ["OFFLINE"] = "1"
    os.environ.setdefault("SOLVER_TIME_LIMIT", "120")
    for k in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_JWT_SECRET"):
        os.environ.pop(k, None)
    build_frontend()
    sys.path.insert(0, ROOT)
    from backend.app import app  # noqa: E402

    port = int(os.environ.get("PORT", "5050"))
    url = f"http://127.0.0.1:{port}"
    print(f"\nUniSchedule is running offline at {url}  (Ctrl+C to stop)")
    print(f"Data file: {os.path.join(ROOT, 'instance', 'unischedule.db')}\n")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, threaded=True, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
