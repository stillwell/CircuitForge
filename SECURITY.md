# CircuitForge — Security Policy

**Version 0.4.0 · 2026**

## Reporting a vulnerability

Please report suspected security issues **privately** to
**andrew.stillwell@enlightec.com** (PGP key on request). Do not open
public GitHub issues for suspected vulnerabilities.

We will acknowledge receipt within **2 business days** and give you a
more detailed update within **10 business days**. We ask that you:

- Give us a reasonable window to patch before public disclosure (90
  days is the default; we will negotiate a shorter window for
  actively-exploited issues).
- Avoid testing against production deployments you do not own; use the
  installer's `--no-gui --venv /tmp/cf-test` option to build a local
  instance.
- Avoid actions that could harm availability or integrity of other
  users' running services.

We are happy to acknowledge researchers in release notes if requested.

## Supported versions

CircuitForge is at an early stage. We patch security issues in the
latest tagged release on the default branch. There is no extended
support window for older minor versions yet.

## Threat model

CircuitForge is a tool for circuit design, simulation, and PCB layout.
Its primary attack surfaces are:

1. **REST API (`run_cloud.py`)** — JWT auth via HMAC-SHA256 (access
   tokens and refresh tokens are typed and not interchangeable),
   PBKDF2-SHA256 password hashing (200 k iterations, 16-byte salt). There
   is no default password: on first start the first `admin` account gets
   `CIRCUITFORGE_ADMIN_PASSWORD`, or a random password that is printed
   once to stdout and must be changed at first login. Failed logins are
   throttled per client address.
2. **Web portal (`run_web.py`)** — session-cookie auth, `HttpOnly` +
   `SameSite=Lax` by default. Static images are served from a fixed
   allow-list; per-session work folders are keyed by a validated random id.
3. **Secrets** — the API and the portal refuse to start in production when
   `CIRCUITFORGE_JWT_SECRET` / `CIRCUITFORGE_SESSION_SECRET` are unset or
   one of the published placeholders. `CIRCUITFORGE_DEV=1` (or `--dev`)
   is the explicit development mode, which uses random per-process
   secrets and binds the dev server to 127.0.0.1.
4. **SPICE deck parser** — operates on attacker-controlled text. No
   `eval()` or `exec()` is used; `{expr}` parameters go through a small
   whitelisted AST evaluator. `.include` is confined to the deck's folder
   (no absolute paths, no `..` escapes, cycle and depth limits), and
   subcircuit expansion is capped. Simulation requests are capped at
   200 000 points and request bodies at `CIRCUITFORGE_MAX_UPLOAD_MB`
   (default 16 MB). Reports of parser-confusion or denial-of-service via
   crafted decks are welcome.
5. **KiCAD / Eagle / Altium importers** — parse third-party files.
   The KiCAD parser uses an in-house, non-recursive S-expression reader
   with a nesting limit; Eagle uses `xml.etree.ElementTree` from the stdlib.
6. **Dependency supply chain** — `numpy`; with the `server` extra `flask`,
   `flask-cors`, `gunicorn`; with the `gui` extra `PyQt5` / `PySide6` and
   `matplotlib`; optionally `qrcode`.

## Hardening recommendations

When deploying CircuitForge as a service:

- Always set `CIRCUITFORGE_JWT_SECRET` and
  `CIRCUITFORGE_SESSION_SECRET` to long random values
  (`openssl rand -hex 32`); the services will not start without them.
- Restrict `CIRCUITFORGE_ALLOWED_ORIGINS` to your trusted origins
  instead of `*`.
- Use the bundled systemd units (`systemd/circuitforge-{api,web}.service`)
  or the Kubernetes manifests (`k8s/deployment.yaml`) — both run as a
  dedicated non-root user with `NoNewPrivileges`, `ProtectSystem=strict`,
  capability drop, and `seccompProfile: RuntimeDefault`.
- Set `CIRCUITFORGE_ADMIN_PASSWORD` for the first start, or copy the
  generated password from the log and change it at first login
  (`POST /api/v1/auth/change-password` or the portal's Password page).
- Run the services under Gunicorn (`run_cloud.py`, `run_web.py --prod`,
  the Docker image and the Kubernetes manifests all do); never expose the
  Flask development server.

## Contact

Security disclosures and inquiries:

- **Email**:  andrew.stillwell@enlightec.com
- **Company**: Enlightec Ltd., <https://www.enlightec.com>
- **Maintainer**: Robert Andrew Stillwell
