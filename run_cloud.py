#!/usr/bin/env python3
"""Cloud API launcher for CircuitForge.

    python run_cloud.py          Gunicorn on HOST:PORT (default 0.0.0.0:8080).
                                 Needs CIRCUITFORGE_JWT_SECRET.
    python run_cloud.py --dev    Flask development server on 127.0.0.1:8080
                                 (HOST overrides) in development mode (random
                                 secret if none is set). The Werkzeug debugger
                                 is enabled only on a loopback address.

Mirrors the MedPharm ERP run_cloud.py pattern.
"""

import os
import sys


def main():
    port = int(os.environ.get("PORT", "8080"))
    workers = int(os.environ.get("WORKERS", "2"))

    if "--dev" in sys.argv:
        host = os.environ.get("HOST", "127.0.0.1")
        os.environ.setdefault("CIRCUITFORGE_DEV", "1")
        from circuitforge.server.api import run
        run(host=host, port=port, debug=host in ("127.0.0.1", "localhost", "::1"))
        return

    host = os.environ.get("HOST", "0.0.0.0")
    # Fail fast (before forking workers) if the secret is missing, and
    # create the first admin account once, in this process.
    from circuitforge.server.api import create_app
    create_app()
    try:
        import gunicorn  # noqa: F401
    except ImportError:
        print("gunicorn is not installed (pip install 'circuitforge[server]'); "
              "refusing to serve production traffic with the Flask dev server. "
              "Use --dev for local development.", file=sys.stderr)
        sys.exit(1)
    os.execvp("gunicorn", [
        "gunicorn",
        "--bind", f"{host}:{port}",
        "--workers", str(workers),
        # /api/v1/library/sync can run for minutes on large catalogues
        "--timeout", os.environ.get("GUNICORN_TIMEOUT", "600"),
        "--access-logfile", "-",
        "--error-logfile", "-",
        "circuitforge.server.api:create_app()",
    ])


if __name__ == "__main__":
    main()
