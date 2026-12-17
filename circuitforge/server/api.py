"""CircuitForge REST API.

A Flask service exposing the simulator, library, format I/O, and PCB ops
over HTTP. Mirrors the multi-tier deployment pattern used by MedPharm ERP
(run_cloud.py): JWT auth, CORS, health check, environment-driven config,
Gunicorn-ready.

Endpoints
---------
    GET  /api/v1/health
    POST /api/v1/auth/login                {username, password} → tokens
    POST /api/v1/auth/refresh              {refresh_token}      → access
    GET  /api/v1/library                   ?q=…
    GET  /api/v1/library/<name>
    POST /api/v1/simulate/op               body: SPICE deck (text or JSON)
    POST /api/v1/simulate/dc               body: {deck, source, start, stop, step}
    POST /api/v1/simulate/ac               body: {deck, fstart, fstop, ppd}
    POST /api/v1/simulate/tran             body: {deck, tstop, dt, tstart?}
    POST /api/v1/convert/spice-to-svg      body: {deck}
    POST /api/v1/pcb/gerber                body: KiCAD .kicad_pcb text → zip
    POST /api/v1/pcb/drill                 body: KiCAD .kicad_pcb text → drl
    POST /api/v1/pcb/drc                   body: KiCAD .kicad_pcb text → violations
    GET  /api/v1/qr                        → ngrok QR PNG (if configured)
    GET  /api/v1/server-config             → JSON for mobile/desktop clients
"""

import io
import json
import os
import tempfile
import zipfile

from flask import Flask, request, jsonify, send_file, g, abort
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from circuitforge import __version__
from .auth import (encode, decode, require_auth, require_auth_allow_password_change,
                   issue_token_pair, load_users, save_users, verify_password,
                   create_user, validate_new_user, ensure_admin_user, set_password,
                   MIN_PASSWORD_LENGTH)
from .security import (resolve_secret, max_content_length, LimitError,
                       check_tran, check_dc, check_ac, LoginThrottle)


class BadRequest(ValueError):
    """Client error with a message that is safe to return (HTTP 400)."""


def create_app(config=None):
    app = Flask(__name__)
    app.config["JWT_TTL_SECONDS"] = int(os.environ.get(
        "CIRCUITFORGE_TOKEN_TTL", 3600))
    app.config["ALLOWED_ORIGINS"] = os.environ.get(
        "CIRCUITFORGE_ALLOWED_ORIGINS", "*")
    app.config["MAX_CONTENT_LENGTH"] = max_content_length()
    if config:
        app.config.update(config)
    # Refuses to start in production without a real secret.
    app.config["JWT_SECRET"] = resolve_secret(
        "CIRCUITFORGE_JWT_SECRET", app.config, "JWT_SECRET", app.logger)
    app.extensions["cf_login_throttle"] = LoginThrottle()
    CORS(app, origins=app.config["ALLOWED_ORIGINS"])
    _register_routes(app)
    _ensure_default_user(app)
    return app


def _ensure_default_user(app):
    ensure_admin_user(logger=app.logger)


def _body():
    """JSON object body, or 400."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("request body must be a JSON object")
    return body


def _field(body, name, default=None, required=True):
    if name not in body or body[name] is None or body[name] == "":
        if required and default is None:
            raise BadRequest(f"missing field: {name}")
        return default
    return body[name]


def _num(body, name, default=None):
    from circuitforge.core.units import parse_value
    v = _field(body, name, default)
    try:
        return parse_value(v)
    except (ValueError, TypeError):
        raise BadRequest(f"field {name!r} is not a number: {v!r}")


def _parse_deck(deck):
    if not isinstance(deck, str):
        raise BadRequest("deck must be a string")
    from circuitforge.simulation.spice import parse_spice
    try:
        nl, _ = parse_spice(deck)
    except ValueError as e:
        raise BadRequest(f"cannot parse deck: {e}")
    return nl


def _read_board(pcb_text, tmpdir):
    from circuitforge.io import read_kicad_pcb
    pcb_path = os.path.join(tmpdir, "in.kicad_pcb")
    with open(pcb_path, "w", encoding="utf-8") as f:
        f.write(pcb_text)
    try:
        return read_kicad_pcb(pcb_path)
    except (ValueError, IndexError, TypeError) as e:
        raise BadRequest(f"cannot read board: {e}")


def _register_routes(app):

    @app.errorhandler(HTTPException)
    def _http_err(e):
        return jsonify({"error": e.name, "message": e.description}), e.code

    @app.errorhandler(BadRequest)
    @app.errorhandler(LimitError)
    def _bad_request(e):
        return jsonify({"error": "Bad Request", "message": str(e)}), 400

    @app.errorhandler(Exception)
    def _err(e):
        if isinstance(e, HTTPException):
            return _http_err(e)
        app.logger.exception("unhandled error")
        return jsonify({"error": "Internal Server Error",
                        "message": "internal error; see the server log"}), 500

    @app.before_request
    def _size_limit():
        # Werkzeug enforces MAX_CONTENT_LENGTH only when it parses a form
        # (and, in newer versions, when the body is read); check the header
        # up front so raw text and JSON bodies are covered on every version.
        limit = app.config.get("MAX_CONTENT_LENGTH")
        if limit and (request.content_length or 0) > limit:
            abort(413)

    throttle = app.extensions["cf_login_throttle"]

    # ---- health & config ----
    @app.route("/api/v1/health")
    def health():
        return jsonify({
            "status": "ok",
            "service": "circuitforge",
            "version": __version__,
            "endpoints": _endpoint_index(app),
        })

    @app.route("/api/v1/server-config")
    def server_config():
        public_url = _read_public_url()
        return jsonify({
            "api_base": (public_url + "/api/v1") if public_url else None,
            "version": __version__,
            "features": ["simulate", "library", "gerber", "drill", "drc", "kicad-io"],
        })

    # ---- auth ----
    @app.route("/api/v1/auth/login", methods=["POST"])
    def login():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            body = {}
        u = body.get("username", ""); p = body.get("password", "")
        if not isinstance(u, str) or not isinstance(p, str):
            return jsonify({"error": "invalid credentials"}), 401
        keys = (f"ip:{request.remote_addr}", f"user:{request.remote_addr}:{u}")
        if throttle.blocked(*keys):
            return jsonify({"error": "too many failed logins; try again later"}), 429
        users = load_users()
        if not verify_password(users, u, p):
            throttle.failure(*keys)
            return jsonify({"error": "invalid credentials"}), 401
        throttle.success(keys[1])
        must_change = bool(users[u].get("must_change_password"))
        access, refresh = issue_token_pair(
            u, users[u]["role"], app.config["JWT_SECRET"],
            access_ttl=app.config["JWT_TTL_SECONDS"],
            extra={"pwchange": True} if must_change else None)
        return jsonify({"access_token": access, "refresh_token": refresh,
                        "token_type": "Bearer", "username": u,
                        "role": users[u]["role"],
                        "must_change_password": must_change})

    @app.route("/api/v1/auth/refresh", methods=["POST"])
    def refresh():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            body = {}
        try:
            claims = decode(body.get("refresh_token", ""), app.config["JWT_SECRET"],
                            expected_typ="refresh")
        except ValueError as e:
            return jsonify({"error": str(e)}), 401
        users = load_users()
        rec = users.get(claims.get("sub"))
        if rec is None:
            return jsonify({"error": "account no longer exists"}), 401
        extra = {"typ": "access"}
        if rec.get("must_change_password"):
            extra["pwchange"] = True
        access = encode(dict({"sub": claims["sub"], "role": rec["role"]}, **extra),
                        app.config["JWT_SECRET"],
                        app.config["JWT_TTL_SECONDS"])
        return jsonify({"access_token": access, "token_type": "Bearer"})

    @app.route("/api/v1/auth/register", methods=["POST"])
    @require_auth
    def register():
        if g.claims.get("role") != "admin":
            return jsonify({"error": "admin only"}), 403
        body = _body()
        u = body.get("username", ""); p = body.get("password", "")
        role = body.get("role", "user")
        err = validate_new_user(u, p, role)
        if err:
            return jsonify({"error": err}), 400
        users = load_users()
        if u in users:
            return jsonify({"error": f"user {u!r} already exists"}), 409
        users[u] = create_user(u, p, role=role)
        save_users(users)
        return jsonify({"created": u, "role": role}), 201

    @app.route("/api/v1/auth/change-password", methods=["POST"])
    @require_auth_allow_password_change
    def change_password():
        body = _body()
        old = body.get("old_password", ""); new = body.get("new_password", "")
        user = g.claims.get("sub")
        users = load_users()
        if not verify_password(users, user, old if isinstance(old, str) else ""):
            return jsonify({"error": "old password is wrong"}), 403
        if not isinstance(new, str) or len(new) < MIN_PASSWORD_LENGTH:
            return jsonify({"error": f"new password must be at least "
                                     f"{MIN_PASSWORD_LENGTH} characters"}), 400
        if new == old:
            return jsonify({"error": "new password must differ from the old one"}), 400
        set_password(user, new)
        access, refresh = issue_token_pair(user, users[user]["role"],
                                           app.config["JWT_SECRET"],
                                           access_ttl=app.config["JWT_TTL_SECONDS"])
        return jsonify({"changed": True, "access_token": access,
                        "refresh_token": refresh, "token_type": "Bearer"})

    @app.route("/api/v1/auth/me")
    @require_auth_allow_password_change
    def me():
        return jsonify(g.claims)

    # ---- library ----
    @app.route("/api/v1/library")
    @require_auth
    def library_search():
        from circuitforge.components.library import ComponentLibrary
        lib = ComponentLibrary().load_default()
        q = request.args.get("q", "")
        kind = request.args.get("kind")
        entries = lib.search(q, kind=kind) if q else list(lib)
        return jsonify({
            "total": len(lib),
            "matches": len(entries),
            "entries": [_lib_entry(e) for e in entries[:200]],
        })

    @app.route("/api/v1/library/<name>")
    @require_auth
    def library_get(name):
        from circuitforge.components.library import ComponentLibrary
        e = ComponentLibrary().load_default().get(name)
        if e is None:
            return jsonify({"error": "not found"}), 404
        return jsonify(_lib_entry(e))

    # ---- DB-backed library (millions of parts) ----
    @app.route("/api/v1/library/db")
    @require_auth
    def library_db_search():
        from circuitforge.database import ComponentDB, vendor_links
        from dataclasses import asdict
        db = ComponentDB()
        try:
            q = request.args.get("q", "")
            try:
                page = max(1, int(request.args.get("page", 1)))
                page_size = min(200, max(1, int(request.args.get("page_size", 50))))
            except ValueError:
                raise BadRequest("page and page_size must be integers")
            page = min(page, 100_000)
            offset = (page - 1) * page_size
            results = db.search(q,
                                source=request.args.get("source"),
                                category=request.args.get("category"),
                                package=request.args.get("package"),
                                manufacturer=request.args.get("manufacturer"),
                                limit=page_size, offset=offset)
            payload = []
            for r in results:
                d = asdict(r)
                d["vendor_links"] = vendor_links(r)
                payload.append(d)
            return jsonify({
                "page": page, "page_size": page_size,
                "total": db.count(), "returned": len(results),
                "results": payload,
            })
        finally:
            db.close()

    @app.route("/api/v1/library/db/<int:rec_id>")
    @require_auth
    def library_db_get(rec_id):
        from circuitforge.database import ComponentDB, vendor_links
        from dataclasses import asdict
        with ComponentDB() as db:
            rec = db.get_by_id(rec_id)
            if rec is None:
                return jsonify({"error": "not found"}), 404
            d = asdict(rec)
            d["vendor_links"] = vendor_links(rec)
            return jsonify(d)

    @app.route("/api/v1/library/db/stats")
    @require_auth
    def library_db_stats():
        from circuitforge.database import ComponentDB
        with ComponentDB() as db:
            return jsonify(db.stats())

    @app.route("/api/v1/library/sources")
    @require_auth
    def library_sources():
        from circuitforge.database.loaders import LOADERS
        out = []
        for name, cls in LOADERS.items():
            inst = cls()
            out.append({"name": name,
                        "description": cls.description,
                        "available": inst.is_available(),
                        "requires_internet": cls.requires_internet})
        return jsonify({"sources": out})

    @app.route("/api/v1/library/sync", methods=["POST"])
    @require_auth
    def library_sync():
        if g.claims.get("role") != "admin":
            return jsonify({"error": "admin only"}), 403
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise BadRequest("request body must be a JSON object")
        src = body.get("source", "local")
        limit = body.get("limit")
        clear = bool(body.get("clear"))
        from circuitforge.database import ComponentDB, get_loader
        try:
            loader_cls = get_loader(str(src))
        except Exception:
            raise BadRequest(f"unknown source {src!r}")
        with ComponentDB() as db:
            loader = loader_cls()
            if not loader.is_available():
                return jsonify({"error": f"loader {src} not configured"}), 400
            if clear:
                db.clear_source(src)
            try:
                added, updated = loader.sync(db, limit=limit)
            except Exception as e:
                app.logger.exception("library sync failed")
                return jsonify({"error": "sync failed", "type": type(e).__name__}), 500
            return jsonify({"source": src, "added": added,
                            "updated": updated, "total": db.count(src)})

    # ---- simulation ----
    @app.route("/api/v1/simulate/op", methods=["POST"])
    @require_auth
    def sim_op():
        deck = _extract_deck()
        from circuitforge.simulation import dc_operating_point
        nl = _parse_deck(deck)
        op = _simulate(lambda: dc_operating_point(nl))
        return jsonify({"analysis": "op", "operating_point": op,
                        "warnings": list(getattr(nl, "warnings", []))})

    @app.route("/api/v1/simulate/dc", methods=["POST"])
    @require_auth
    def sim_dc():
        body = _body()
        from circuitforge.simulation import Simulator
        source = _field(body, "source")
        start, stop, step = check_dc(_num(body, "start"), _num(body, "stop"),
                                     _num(body, "step"))
        nl = _parse_deck(_field(body, "deck"))
        r = _simulate(lambda: Simulator(nl).dc(source, start, stop, step))
        return jsonify(_result_to_json(r, nl))

    @app.route("/api/v1/simulate/ac", methods=["POST"])
    @require_auth
    def sim_ac():
        body = _body()
        from circuitforge.simulation import Simulator
        fstart, fstop, ppd = check_ac(_num(body, "fstart"), _num(body, "fstop"),
                                      body.get("ppd", 20))
        nl = _parse_deck(_field(body, "deck"))
        r = _simulate(lambda: Simulator(nl).ac(fstart, fstop, ppd))
        return jsonify(_result_to_json(r, nl))

    @app.route("/api/v1/simulate/tran", methods=["POST"])
    @require_auth
    def sim_tran():
        body = _body()
        from circuitforge.simulation import Simulator
        tstop, dt, tstart = check_tran(_num(body, "tstop"), _num(body, "dt"),
                                       _num(body, "tstart", default="0"))
        nl = _parse_deck(_field(body, "deck"))
        r = _simulate(lambda: Simulator(nl).tran(tstop, dt, tstart))
        return jsonify(_result_to_json(r, nl))

    # ---- format I/O ----
    @app.route("/api/v1/pcb/gerber", methods=["POST"])
    @require_auth
    def pcb_gerber():
        from circuitforge.io import read_kicad_pcb, write_gerber_set
        pcb_text = _extract_deck()
        with tempfile.TemporaryDirectory() as d:
            board = _read_board(pcb_text, d)
            gbr_dir = os.path.join(d, "gerbers")
            paths = write_gerber_set(board, gbr_dir)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for p in paths:
                    z.write(p, arcname=os.path.basename(p))
            buf.seek(0)
            return send_file(buf, mimetype="application/zip",
                             as_attachment=True, download_name="gerbers.zip")

    @app.route("/api/v1/pcb/drill", methods=["POST"])
    @require_auth
    def pcb_drill():
        from circuitforge.io import read_kicad_pcb, write_excellon
        pcb_text = _extract_deck()
        with tempfile.TemporaryDirectory() as d:
            board = _read_board(pcb_text, d)
            drl_path = os.path.join(d, "out.drl")
            write_excellon(board, drl_path)
            return send_file(drl_path, mimetype="text/plain",
                             as_attachment=True, download_name="drill.drl")

    @app.route("/api/v1/pcb/drc", methods=["POST"])
    @require_auth
    def pcb_drc():
        from circuitforge.io import read_kicad_pcb
        from circuitforge.pcb import DRC
        pcb_text = _extract_deck()
        with tempfile.TemporaryDirectory() as d:
            board = _read_board(pcb_text, d)
            violations = DRC().run(board)
            return jsonify({
                "violations": [
                    {"severity": v.severity, "rule": v.rule,
                     "message": v.message, "location": v.location}
                    for v in violations
                ]
            })

    # ---- ngrok QR ----
    @app.route("/api/v1/qr")
    def qr():
        from .qr import generate_qr_for_config
        path = generate_qr_for_config()
        if path is None or not os.path.exists(path):
            return jsonify({"error": "no public URL available"}), 404
        return send_file(path, mimetype="image/png")


def _lib_entry(e):
    return {"name": e.name, "kind": e.kind, "description": e.description,
            "value": e.value, "footprint": e.footprint, "pins": e.pins,
            "manufacturer": e.manufacturer, "datasheet": e.datasheet}


def _extract_deck():
    """Accept body as text/plain, application/x-spice, or JSON with 'deck' key."""
    if request.is_json:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise BadRequest("request body must be a JSON object")
        deck = body.get("deck")
        if not isinstance(deck, str) or not deck:
            raise BadRequest("missing field: deck")
        return deck
    return request.get_data(as_text=True)


def _simulate(fn):
    """Run a simulation; numeric failures become 400s with their message."""
    try:
        return fn()
    except (ValueError, ArithmeticError) as e:
        raise BadRequest(f"simulation failed: {e}")


def _result_to_json(result, nl=None):
    out = {"analysis": result.analysis,
           "meta": result.meta or {}}
    if nl is not None:
        out["warnings"] = list(getattr(nl, "warnings", []))
    if result.independent is not None:
        out["x"] = list(map(float, result.independent.real
                            if hasattr(result.independent, "real")
                            else result.independent))
    if result.operating_point:
        out["operating_point"] = result.operating_point
    if result.waveforms:
        out["waveforms"] = {}
        for k, v in result.waveforms.items():
            if hasattr(v, "real"):
                out["waveforms"][k] = list(map(float, v.real.tolist() if hasattr(v.real, "tolist") else v.real))
            else:
                out["waveforms"][k] = list(map(float, v))
    return out


def _endpoint_index(app):
    return sorted(rule.rule for rule in app.url_map.iter_rules()
                  if rule.rule.startswith("/api/"))


def _read_public_url():
    p = os.environ.get("CIRCUITFORGE_DATA_DIR",
                       os.path.join(os.path.dirname(__file__), "..", "..", "data"))
    path = os.path.join(p, "ngrok_public_url.txt")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    return None


# ----------------------------------------------------------------------

_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def run(host="127.0.0.1", port=8080, debug=False):
    """Convenience: launch the API directly (uses the Flask dev server).

    The interactive debugger is only ever enabled on a loopback address.
    """
    if debug and host not in _LOCAL_HOSTS:
        import sys
        print(f"Refusing to enable the debugger on {host}; running without it.",
              file=sys.stderr)
        debug = False
    app = create_app({"DEV": True} if debug else None)
    app.run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    import sys
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "127.0.0.1")
    run(host=host, port=port,
        debug="--debug" in sys.argv)
