"""Browser portal for CircuitForge.

A self-contained Flask app — login, deck editor, simulation runner, waveform
viewer, library browser, PCB export. No external CDNs at runtime (Plotly is
served locally if vendored; otherwise rendered via inline canvas).

Production deployments must set CIRCUITFORGE_SESSION_SECRET and
CIRCUITFORGE_JWT_SECRET; see circuitforge.server.security for the
development-mode switch.
"""

import io
import os
import secrets
import shutil
import tempfile
import zipfile
from functools import wraps

from flask import (Flask, request, jsonify, render_template, redirect,
                   url_for, session, flash, send_file, abort,
                   render_template_string, Response)

from circuitforge import resources
from circuitforge.server.security import (
    resolve_secret, max_content_length, valid_sid, LimitError,
    check_tran, check_dc, check_ac, LoginThrottle)


# The only files /images/<name> will serve.
ALLOWED_IMAGES = frozenset({"enlightec-ltd.png", "enlightec-ltd-circuit-forge.png"})


def _data_root():
    return os.environ.get("CIRCUITFORGE_DATA_DIR",
                          os.path.join(os.path.dirname(__file__), "..", "..", "data"))


def _session_dir(create=True):
    """Per-user scratch directory keyed by a random 32-hex session id."""
    sid = session.get("sid")
    if not valid_sid(sid):
        sid = secrets.token_hex(16)
        session["sid"] = sid
    d = os.path.abspath(os.path.join(_data_root(), "web_sessions", sid))
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def _saved_path(name):
    p = os.path.join(_session_dir(create=False), name)
    return p if os.path.exists(p) else None


def _remove_session_dir():
    sid = session.get("sid")
    if valid_sid(sid):
        d = os.path.abspath(os.path.join(_data_root(), "web_sessions", sid))
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)


def login_required(view):
    """Redirect to /login unless signed in (JSON 401 for API-ish routes)."""
    @wraps(view)
    def wrapper(*args, **kw):
        if not session.get("user"):
            if request.method != "GET" and request.path.startswith("/simulate"):
                return jsonify({"error": "not authenticated"}), 401
            return redirect(url_for("login"))
        return view(*args, **kw)
    return wrapper


_PASSWORD_PAGE = """{% extends "base.html" %}
{% block title %}Change password — CircuitForge{% endblock %}
{% block content %}
<section class="card narrow">
  <h1>Change password</h1>
  {% if forced %}<p>You must choose a new password before continuing.</p>{% endif %}
  <form method="post">
    <label>Current password <input name="old_password" type="password" required></label>
    <label>New password <input name="new_password" type="password" required
           minlength="{{ minlen }}"></label>
    <label>Repeat new password <input name="new_password2" type="password" required
           minlength="{{ minlen }}"></label>
    <button type="submit">Change password</button>
  </form>
</section>
{% endblock %}
"""


def create_app(config=None):
    app = Flask(__name__,
                template_folder=os.path.join(os.path.dirname(__file__), "templates"),
                static_folder=os.path.join(os.path.dirname(__file__), "static"))
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["MAX_CONTENT_LENGTH"] = max_content_length()
    if config:
        app.config.update(config)
    # Both refuse to start in production without real secrets.
    app.secret_key = resolve_secret("CIRCUITFORGE_SESSION_SECRET", app.config,
                                    "SECRET_KEY", app.logger)
    app.config["JWT_SECRET"] = resolve_secret("CIRCUITFORGE_JWT_SECRET", app.config,
                                              "JWT_SECRET", app.logger)
    throttle = LoginThrottle()

    from circuitforge.server.auth import ensure_admin_user
    ensure_admin_user(logger=app.logger)

    @app.before_request
    def _size_limit():
        limit = app.config.get("MAX_CONTENT_LENGTH")
        if limit and (request.content_length or 0) > limit:
            abort(413)

    @app.before_request
    def _force_password_change():
        if session.get("must_change_password") and request.endpoint not in (
                "change_password", "logout", "static", "image", "login"):
            if request.method == "GET":
                return redirect(url_for("change_password"))
            return jsonify({"error": "password change required"}), 403
        return None

    @app.errorhandler(413)
    def _too_large(e):
        if request.path.startswith("/simulate"):
            return jsonify({"error": "request too large"}), 413
        flash("Upload too large.", "error")
        return redirect(url_for("workbench")) if session.get("user") else ("Too large", 413)

    @app.route("/")
    @login_required
    def index():
        return render_template("index.html", user=session["user"])

    @app.route("/studio")
    @login_required
    def studio():
        # Serve the single-page Studio with a <base> so its relative asset
        # paths resolve under /static/studio/ (the same file also works
        # opened straight from disk).
        page = os.path.join(app.static_folder, "studio", "index.html")
        if not os.path.isfile(page):
            abort(404)
        with open(page, encoding="utf-8") as fh:
            html = fh.read()
        base = url_for("static", filename="studio/")
        html = html.replace("<head>", '<head>\n  <base href="%s">' % base, 1)
        return Response(html, mimetype="text/html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        from circuitforge.server.auth import load_users, verify_password
        if request.method == "POST":
            u = request.form.get("username", "")
            p = request.form.get("password", "")
            keys = (f"ip:{request.remote_addr}", f"user:{request.remote_addr}:{u}")
            if throttle.blocked(*keys):
                flash("Too many failed sign-ins. Try again in a few minutes.", "error")
                return render_template("login.html"), 429
            users = load_users()
            if verify_password(users, u, p):
                throttle.success(keys[1])
                _remove_session_dir()
                session.clear()
                session["user"] = u
                session["role"] = users[u]["role"]
                session["sid"] = secrets.token_hex(16)
                if users[u].get("must_change_password"):
                    session["must_change_password"] = True
                    return redirect(url_for("change_password"))
                return redirect(url_for("index"))
            throttle.failure(*keys)
            flash("Invalid credentials.", "error")
        return render_template("login.html")

    @app.route("/account/password", methods=["GET", "POST"])
    @login_required
    def change_password():
        from circuitforge.server.auth import (load_users, verify_password,
                                              set_password, MIN_PASSWORD_LENGTH)
        forced = bool(session.get("must_change_password"))
        if request.method == "POST":
            old = request.form.get("old_password", "")
            new = request.form.get("new_password", "")
            new2 = request.form.get("new_password2", "")
            user = session["user"]
            if not verify_password(load_users(), user, old):
                flash("Current password is wrong.", "error")
            elif len(new) < MIN_PASSWORD_LENGTH:
                flash(f"New password must be at least {MIN_PASSWORD_LENGTH} "
                      f"characters.", "error")
            elif new != new2:
                flash("The new passwords do not match.", "error")
            elif new == old:
                flash("The new password must differ from the current one.", "error")
            else:
                set_password(user, new)
                session.pop("must_change_password", None)
                flash("Password changed.", "message")
                return redirect(url_for("index"))
        return render_template_string(_PASSWORD_PAGE, forced=forced,
                                      minlen=MIN_PASSWORD_LENGTH)

    @app.route("/logout")
    def logout():
        _remove_session_dir()
        session.clear()
        return redirect(url_for("login"))

    @app.route("/simulate", methods=["POST"])
    @login_required
    def simulate():
        deck = request.form.get("deck", "")
        analysis = request.form.get("analysis", "op")
        try:
            from circuitforge.simulation.spice import parse_spice
            from circuitforge.simulation import Simulator
            from circuitforge.core.units import parse_value

            def num(name, default=None):
                v = request.form.get(name, default)
                if v is None or v == "":
                    raise LimitError(f"missing field: {name}")
                try:
                    return parse_value(v)
                except ValueError:
                    raise LimitError(f"field {name!r} is not a number")

            # validate the sweep before doing any work
            if analysis == "dc":
                source = request.form.get("source", "")
                if not source:
                    raise LimitError("missing field: source")
                start, stop, step = check_dc(num("start"), num("stop"), num("step"))
            elif analysis == "ac":
                fstart, fstop, ppd = check_ac(num("fstart"), num("fstop"),
                                              request.form.get("ppd", 20))
            elif analysis == "tran":
                tstop, dt, tstart = check_tran(num("tstop"), num("dt"),
                                               num("tstart", "0"))
            elif analysis != "op":
                return jsonify({"error": "unknown analysis"}), 400

            nl, _ = parse_spice(deck)
            warnings = list(getattr(nl, "warnings", []))
            sim = Simulator(nl)
            if analysis == "op":
                r = sim.op()
                return jsonify({"analysis": "op",
                                "operating_point": r.operating_point,
                                "warnings": warnings})
            if analysis == "dc":
                r = sim.dc(source, start, stop, step)
            elif analysis == "ac":
                r = sim.ac(fstart, fstop, ppd)
            else:
                r = sim.tran(tstop, dt, tstart)
            return jsonify({
                "analysis": r.analysis,
                "x": list(map(float, getattr(r.independent, "real", r.independent))),
                "waveforms": {k: [float(getattr(v, "real", v)) for v in arr]
                              for k, arr in r.waveforms.items()},
                "nets": sorted(r.waveforms.keys()),
                "warnings": warnings,
            })
        except (ValueError, ArithmeticError, KeyError) as e:
            return jsonify({"error": str(e), "type": type(e).__name__}), 400
        except Exception:
            app.logger.exception("simulation failed")
            return jsonify({"error": "internal error during simulation"}), 500

    @app.route("/library")
    @login_required
    def library():
        prefs = session.get("library_prefs") or {}
        try:
            default_page_size = int(prefs.get("page_size", 25))
        except (TypeError, ValueError):
            default_page_size = 25
        default_source = prefs.get("default_source", "") or None
        count_mode = prefs.get("count_mode", "fast")
        try:
            page = max(1, min(100_000, int(request.args.get("page", 1))))
        except (TypeError, ValueError):
            page = 1
        # Prefer the DB-backed catalog if it has any rows; fall back to JSON.
        db = None
        try:
            from circuitforge.database import ComponentDB, vendor_links
            from dataclasses import asdict
            db = ComponentDB()
            # Avoid the slow exact COUNT(*) on page load — use fast estimate
            # for "DB has anything?" gate, exact count only when user asks.
            est = db.fast_count_estimate()
            if est > 0:
                try:
                    page_size = int(request.args.get("page_size", default_page_size))
                except (TypeError, ValueError):
                    page_size = default_page_size
                page_size = max(10, min(200, page_size))
                q = request.args.get("q", "")
                src = request.args.get("source") or default_source
                # Fetch one extra row to know whether a next page exists,
                # without paying for a separate COUNT.
                rows = db.search(q, source=src,
                                 limit=page_size + 1,
                                 offset=(page - 1) * page_size)
                has_next = len(rows) > page_size
                rows = rows[:page_size]
                payload = []
                for r in rows:
                    d = asdict(r)
                    d["vendor_links"] = vendor_links(r)
                    payload.append(d)

                # Total count: cached (module-wide) for 5 min so paginator
                # headers don't repeatedly run the expensive query.
                if count_mode == "exact" or request.args.get("count") == "exact":
                    total = db.cached_count(source=src)
                    total_is_exact = True
                else:
                    total = est
                    total_is_exact = False
                sources = db.sources()
                return render_template(
                    "library.html",
                    entries=None,
                    db_rows=payload,
                    sources=sources,
                    page=page, page_size=page_size,
                    has_next=has_next,
                    total=total, total_is_exact=total_is_exact,
                    query=q, selected_source=src,
                    page_size_options=[10, 25, 50, 100, 200],
                )
        except Exception:
            app.logger.exception("component database unavailable; "
                                 "falling back to the built-in library")
        finally:
            if db is not None:
                db.close()
        from circuitforge.components.library import ComponentLibrary
        lib = ComponentLibrary().load_default()
        q = request.args.get("q", "")
        entries = lib.search(q) if q else list(lib)
        entries = sorted(entries, key=lambda e: (e.kind, e.name))
        return render_template("library.html", entries=entries,
                               total=len(lib), query=q,
                               db_rows=None, sources=[], page=1, page_size=999,
                               selected_source=None)

    @app.route("/help")
    def help_page():
        return render_template("help.html")

    @app.route("/settings/library", methods=["GET", "POST"])
    @login_required
    def library_settings():
        if request.method == "POST":
            prefs = session.get("library_prefs") or {}
            ps = request.form.get("page_size", "25")
            try:
                ps = int(ps)
            except ValueError:
                ps = 25
            prefs["page_size"] = max(10, min(200, ps))
            prefs["default_source"] = request.form.get("default_source") or ""
            count_mode = request.form.get("count_mode", "fast")
            prefs["count_mode"] = count_mode if count_mode in ("fast", "exact") else "fast"
            prefs["sort"] = request.form.get("sort", "stock")
            session["library_prefs"] = prefs
            flash("Library settings saved.", "message")
            return redirect(url_for("library"))
        prefs = session.get("library_prefs") or {}
        sources = []
        try:
            from circuitforge.database import ComponentDB
            with ComponentDB() as db:
                sources = db.sources()
        except Exception:
            pass
        return render_template("library_settings.html",
                               prefs=prefs, sources=sources)

    @app.route("/images/<path:name>")
    def image(name):
        # Public (the login page shows the banner), so only the bundled
        # logos are served — never an arbitrary path.
        if name not in ALLOWED_IMAGES:
            abort(404)
        p = resources.path(name)
        if not p:
            abort(404)
        return send_file(p, mimetype="image/png", max_age=3600)

    # ===== Workbench: upload artefacts, then export / DRC / autoroute =====

    @app.route("/workbench", methods=["GET", "POST"])
    @login_required
    def workbench():
        d = _session_dir()
        if request.method == "POST":
            f = request.files.get("file")
            kind = request.form.get("kind")
            if not f or not kind:
                flash("Pick a file and a kind.", "error")
                return redirect(url_for("workbench"))
            target = {"spice": "deck.cir",
                      "board": "board.kicad_pcb",
                      "sch":   "schematic.kicad_sch"}.get(kind)
            if not target:
                flash("Unknown artefact kind.", "error")
                return redirect(url_for("workbench"))
            f.save(os.path.join(d, target))
            flash(f"Uploaded {os.path.basename(f.filename or '')} as {kind}.", "message")
            return redirect(url_for("workbench"))

        # Snapshot of what's loaded for this session.
        loaded = {
            "deck": _saved_path("deck.cir"),
            "board": _saved_path("board.kicad_pcb"),
            "schematic": _saved_path("schematic.kicad_sch"),
        }
        return render_template("workbench.html", loaded=loaded)

    @app.route("/workbench/clear", methods=["POST"])
    @login_required
    def workbench_clear():
        d = _session_dir(create=False)
        if os.path.isdir(d):
            shutil.rmtree(d)
        flash("Workbench cleared.", "message")
        return redirect(url_for("workbench"))

    def _load_board(path):
        from circuitforge.io import read_kicad_pcb
        try:
            return read_kicad_pcb(path)
        except (ValueError, IndexError, TypeError) as e:
            flash(f"Could not read the board: {e}", "error")
            return None

    # ----- exports -----
    @app.route("/export/spice")
    @login_required
    def export_spice():
        path = _saved_path("deck.cir")
        if not path:
            abort(404)
        return send_file(path, as_attachment=True, download_name="circuit.cir")

    @app.route("/export/bom")
    @login_required
    def export_bom():
        path = _saved_path("deck.cir")
        if not path:
            abort(404)
        from circuitforge.io import read_spice_deck, write_bom_csv
        nl, _ = read_spice_deck(path)
        out = os.path.join(_session_dir(), "bom.csv")
        write_bom_csv(nl, out)
        return send_file(out, as_attachment=True, download_name="bom.csv")

    @app.route("/export/gerber")
    @login_required
    def export_gerber():
        pcb = _saved_path("board.kicad_pcb")
        if not pcb:
            abort(404)
        from circuitforge.io import write_gerber_set
        board = _load_board(pcb)
        if board is None:
            return redirect(url_for("workbench"))
        with tempfile.TemporaryDirectory() as tmp:
            gbr_dir = os.path.join(tmp, "gerbers")
            paths = write_gerber_set(board, gbr_dir)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in paths:
                    zf.write(p, arcname=os.path.basename(p))
            buf.seek(0)
        return send_file(buf, mimetype="application/zip",
                         as_attachment=True, download_name="gerbers.zip")

    @app.route("/export/drill")
    @login_required
    def export_drill():
        pcb = _saved_path("board.kicad_pcb")
        if not pcb:
            abort(404)
        from circuitforge.io import write_excellon
        board = _load_board(pcb)
        if board is None:
            return redirect(url_for("workbench"))
        out = os.path.join(_session_dir(), "board.drl")
        write_excellon(board, out)
        return send_file(out, as_attachment=True, download_name="board.drl")

    @app.route("/export/svg")
    @login_required
    def export_svg():
        pcb = _saved_path("board.kicad_pcb")
        if not pcb:
            abort(404)
        from circuitforge.io import export_pcb_svg
        board = _load_board(pcb)
        if board is None:
            return redirect(url_for("workbench"))
        out = os.path.join(_session_dir(), "board.svg")
        export_pcb_svg(board, out)
        return send_file(out, as_attachment=True, download_name="board.svg")

    # ----- DRC + autoroute -----
    @app.route("/pcb/drc")
    @login_required
    def pcb_drc():
        pcb = _saved_path("board.kicad_pcb")
        if not pcb:
            flash("No board uploaded. Use the Workbench first.", "error")
            return redirect(url_for("workbench"))
        from circuitforge.pcb import DRC
        board = _load_board(pcb)
        if board is None:
            return redirect(url_for("workbench"))
        violations = DRC().run(board)
        return render_template("drc.html", violations=violations,
                               board_stats=board.stats())

    @app.route("/pcb/autoroute", methods=["POST"])
    @login_required
    def pcb_autoroute():
        pcb = _saved_path("board.kicad_pcb")
        if not pcb:
            flash("No board uploaded.", "error")
            return redirect(url_for("workbench"))
        from circuitforge.io import write_kicad_pcb
        from circuitforge.pcb import GridRouter
        board = _load_board(pcb)
        if board is None:
            return redirect(url_for("workbench"))
        rats = board.ratsnest()
        if not rats:
            # Boards read from .kicad_pcb carry pad nets but no Netlist:
            # build the connection list from the pads.
            rats = []
            for net, items in board.net_pads(include_ground=False).items():
                pts = [pl.pad_world(pad) for pl, pad in items]
                rats.extend((net, a, b) for a, b in zip(pts, pts[1:]))
        if not rats:
            flash("Ratsnest is empty — nothing to route.", "message")
            return redirect(url_for("workbench"))
        router = GridRouter(board)
        routed = router.route_netlist(rats)
        # Save the routed board back so the user can re-download it.
        write_kicad_pcb(board, path=os.path.join(_session_dir(), "board.kicad_pcb"))
        msg = f"Autoroute: {len(routed)} of {len(rats)} connections routed."
        if router.failed:
            msg += " Unrouted nets: " + ", ".join(sorted(set(map(str, router.failed))))
        flash(msg, "message")
        return redirect(url_for("workbench"))

    return app


_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def run(host="127.0.0.1", port=5000, debug=False):
    """Run the Flask development server (local use only).

    The interactive debugger is only ever enabled on a loopback address.
    """
    if debug and host not in _LOCAL_HOSTS:
        import sys
        print(f"Refusing to enable the debugger on {host}; running without it.",
              file=sys.stderr)
        debug = False
    create_app({"DEV": True} if debug else None).run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    import sys
    debug = "--debug" in sys.argv
    run(debug=debug)
