#!/usr/bin/env python3
"""Web portal launcher.

    python run_web.py --prod     Gunicorn on HOST:PORT (default 0.0.0.0:5000).
                                 Needs CIRCUITFORGE_SESSION_SECRET and
                                 CIRCUITFORGE_JWT_SECRET.
    python run_web.py [--dev]    Flask development server on 127.0.0.1:5000
                                 (HOST overrides). Development mode: random
                                 secrets if none are set. --debug enables the
                                 Werkzeug debugger, on loopback addresses only.
"""

import os
import sys


def main():
    port = int(os.environ.get("PORT", "5000"))
    if "--prod" not in sys.argv:
        host = os.environ.get("HOST", "127.0.0.1")
        os.environ.setdefault("CIRCUITFORGE_DEV", "1")
        from circuitforge.web.app import run
        run(host=host, port=port, debug="--debug" in sys.argv)
        return
    host = os.environ.get("HOST", "0.0.0.0")
    # Fail fast (before forking workers) if the secrets are missing.
    from circuitforge.web.app import create_app
    create_app()
    try:
        import gunicorn  # noqa: F401
    except ImportError:
        print("gunicorn is not installed (pip install 'circuitforge[server]'); "
              "refusing to serve production traffic with the Flask dev server.",
              file=sys.stderr)
        sys.exit(1)
    os.execvp("gunicorn", [
        "gunicorn", "--bind", f"{host}:{port}",
        "--workers", os.environ.get("WORKERS", "2"),
        "--timeout", os.environ.get("GUNICORN_TIMEOUT", "120"),
        "--access-logfile", "-",
        "--error-logfile", "-",
        "circuitforge.web.app:create_app()",
    ])


if __name__ == "__main__":
    main()
