"""Web portal regressions (path traversal, login on exports, /studio,
session ids, secrets, limits) and ComponentDB paging/count cache.

The portal tests need Flask (pytest.importorskip); the ComponentDB tests
run everywhere.
"""

import os
import re

import pytest

from circuitforge.server import auth
from circuitforge.server.security import InsecureConfigError

STRONG = "w" * 48
PW = "portal-password-1"
SID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def portal(tmp_path, monkeypatch):
    pytest.importorskip("flask")
    monkeypatch.setattr(auth, "DEFAULT_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("CIRCUITFORGE_DATA_DIR", str(tmp_path))
    auth.save_users({"alice": auth.create_user("alice", PW, role="user")})
    from circuitforge.web.app import create_app
    app = create_app({"TESTING": True, "SECRET_KEY": STRONG, "JWT_SECRET": STRONG})
    return app


def _sign_in(client, sid=SID, **extra):
    with client.session_transaction() as s:
        s["user"] = "alice"
        s["role"] = "user"
        s["sid"] = sid
        s.update(extra)


# ---- /images (review finding 1) -------------------------------------------

@pytest.mark.parametrize("name", [
    "../../../../proc/self/environ", "../../server/auth.py", "..%2f..%2fsetup.py",
    "%2e%2e/%2e%2e/README.md", "studio.html", "enlightec-ltd.png/../x",
])
def test_images_refuses_everything_but_the_logos(portal, name):
    r = portal.test_client().get("/images/" + name)
    assert r.status_code == 404


def test_images_serves_logo_without_login(portal):
    r = portal.test_client().get("/images/enlightec-ltd.png")
    assert r.status_code == 200
    assert r.data[:8] == b"\x89PNG\r\n\x1a\n"


# ---- login on exports and /studio (findings 3, 9) ---------------------------

@pytest.mark.parametrize("url", ["/export/spice", "/export/bom", "/export/gerber",
                                 "/export/drill", "/export/svg", "/studio",
                                 "/workbench", "/"])
def test_pages_need_login(portal, url):
    r = portal.test_client().get(url)
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]


def test_simulate_needs_login_json(portal):
    r = portal.test_client().post("/simulate", data={"deck": "x", "analysis": "op"})
    assert r.status_code == 401 and r.is_json


def test_export_with_login_and_nothing_uploaded_is_404(portal):
    c = portal.test_client()
    _sign_in(c)
    assert c.get("/export/spice").status_code == 404


def test_studio_route(portal):
    c = portal.test_client()
    _sign_in(c)
    r = c.get("/studio")
    index = os.path.join(portal.static_folder, "studio", "index.html")
    if os.path.isfile(index):
        assert r.status_code == 200
        assert b'<base href="/static/studio/">' in r.data
        assert b"js/engine.js" in r.data
        assert c.get("/static/studio/js/engine.js").status_code == 200
    else:
        assert r.status_code == 404


def test_nav_has_studio_link(portal):
    r = portal.test_client().get("/help")
    assert r.status_code == 200
    assert re.search(rb'href="/studio"[^>]*>Studio<', r.data)


# ---- session ids (finding 4) ------------------------------------------------

@pytest.mark.parametrize("bad", ["../..", "../../../tmp/evil", "", "ABC", SID.upper(),
                                 SID + "0"])
def test_bad_session_id_is_replaced(portal, tmp_path, bad):
    c = portal.test_client()
    _sign_in(c, sid=bad)
    assert c.get("/workbench").status_code == 200
    with c.session_transaction() as s:
        new = s["sid"]
    assert re.fullmatch(r"[0-9a-f]{32}", new) and new != bad
    sessions = tmp_path / "web_sessions"
    assert sorted(os.listdir(sessions)) == [new]
    assert not (tmp_path / "evil").exists()


def test_login_rotates_sid_and_logout_removes_dir(portal, tmp_path):
    c = portal.test_client()
    _sign_in(c)
    c.get("/workbench")
    assert (tmp_path / "web_sessions" / SID).is_dir()
    r = c.post("/login", data={"username": "alice", "password": PW})
    assert r.status_code == 302
    with c.session_transaction() as s:
        sid = s["sid"]
    assert sid != SID and re.fullmatch(r"[0-9a-f]{32}", sid)
    assert not (tmp_path / "web_sessions" / SID).exists()
    c.get("/workbench")
    assert (tmp_path / "web_sessions" / sid).is_dir()
    c.get("/logout")
    assert not (tmp_path / "web_sessions" / sid).exists()


# ---- secrets and admin bootstrap (finding 2) ----------------------------------

def test_portal_refuses_to_start_without_secrets(tmp_path, monkeypatch):
    pytest.importorskip("flask")
    for k in ("CIRCUITFORGE_JWT_SECRET", "CIRCUITFORGE_SESSION_SECRET",
              "CIRCUITFORGE_DEV"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(auth, "DEFAULT_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("CIRCUITFORGE_ADMIN_PASSWORD", "x-long-password")
    from circuitforge.web.app import create_app
    with pytest.raises(InsecureConfigError):
        create_app()
    monkeypatch.setenv("CIRCUITFORGE_SESSION_SECRET", STRONG)
    with pytest.raises(InsecureConfigError):          # JWT secret still missing
        create_app()
    monkeypatch.setenv("CIRCUITFORGE_JWT_SECRET", "please-replace-me-too")
    with pytest.raises(InsecureConfigError):
        create_app()
    monkeypatch.setenv("CIRCUITFORGE_JWT_SECRET", STRONG)
    app = create_app()
    assert app.secret_key == STRONG
    assert app.config["MAX_CONTENT_LENGTH"] > 0


def test_no_admin_admin_and_forced_password_change(tmp_path, monkeypatch, capsys):
    pytest.importorskip("flask")
    monkeypatch.setattr(auth, "DEFAULT_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("CIRCUITFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CIRCUITFORGE_ADMIN_PASSWORD", raising=False)
    from circuitforge.web.app import create_app
    app = create_app({"TESTING": True, "SECRET_KEY": STRONG, "JWT_SECRET": STRONG})
    pw = re.search(r"password: (\S+)", capsys.readouterr().out).group(1)
    c = app.test_client()
    r = c.post("/login", data={"username": "admin", "password": "admin"})
    assert r.status_code == 200                         # login page again
    with c.session_transaction() as s:
        assert "user" not in s
    r = c.post("/login", data={"username": "admin", "password": pw})
    assert r.status_code == 302 and "/account/password" in r.headers["Location"]
    # every other page sends the user back to the password form
    r = c.get("/workbench")
    assert r.status_code == 302 and "/account/password" in r.headers["Location"]
    assert c.post("/simulate", data={"deck": "x"}).status_code == 403
    r = c.post("/account/password", data={"old_password": pw,
                                          "new_password": "brand-new-pass",
                                          "new_password2": "brand-new-pass"})
    assert r.status_code == 302
    assert c.get("/workbench").status_code == 200
    assert auth.verify_password(auth.load_users(), "admin", "brand-new-pass")
    assert not auth.load_users()["admin"].get("must_change_password")


def test_portal_login_throttle(portal):
    c = portal.test_client()
    for _ in range(10):
        c.post("/login", data={"username": "alice", "password": "wrong"})
    r = c.post("/login", data={"username": "alice", "password": PW})
    assert r.status_code == 429


# ---- simulation limits (finding 10) -----------------------------------------

DECK = "RC\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1u\n.end\n"


@pytest.mark.parametrize("form", [
    {"analysis": "tran", "tstop": "1m", "dt": "0"},
    {"analysis": "tran", "tstop": "1m", "dt": "-1u"},
    {"analysis": "tran", "tstop": "10", "dt": "1n"},
    {"analysis": "tran", "dt": "1u"},
    {"analysis": "dc", "source": "V1", "start": "0", "stop": "1", "step": "0"},
    {"analysis": "dc", "source": "V1", "start": "0", "stop": "1meg", "step": "1m"},
    {"analysis": "ac", "fstart": "1", "fstop": "1g", "ppd": "100000"},
    {"analysis": "bogus"},
])
def test_simulate_rejects_bad_sweeps(portal, form):
    c = portal.test_client()
    _sign_in(c)
    r = c.post("/simulate", data=dict(form, deck=DECK))
    assert r.status_code == 400, r.get_json()


def test_simulate_tran_ok(portal):
    c = portal.test_client()
    _sign_in(c)
    r = c.post("/simulate", data={"deck": DECK, "analysis": "tran",
                                  "tstop": "5m", "dt": "10u"})
    assert r.status_code == 200
    body = r.get_json()
    assert "warnings" in body and "out" in body["waveforms"]


def test_upload_size_limit(portal):
    portal.config["MAX_CONTENT_LENGTH"] = 1024
    c = portal.test_client()
    _sign_in(c)
    r = c.post("/simulate", data={"deck": "*" * 4096, "analysis": "op"})
    assert r.status_code == 413


# ======================= ComponentDB (finding 11) ============================

def _records(n, source="bulk"):
    from circuitforge.database import ComponentRecord
    for i in range(n):
        yield ComponentRecord(source=source, source_id=str(i), mpn=f"RES{i:06d}",
                              manufacturer="Acme", name=f"resistor {i}",
                              description="thick film resistor", category="passive",
                              package="0603", stock=i % 100)


def test_fts_search_deep_page(tmp_path):
    from circuitforge.database import ComponentDB
    db = ComponentDB(str(tmp_path / "c.db"))
    try:
        if not db.fts_available:
            pytest.skip("SQLite built without FTS5")
        n = 33_500                     # more matches than SQLite's 32,766 variables
        db.upsert_many(_records(n))
        page = db.search("resistor", limit=200, offset=33_000)
        assert len(page) == 200
        assert len({r.source_id for r in page}) == 200
        last = db.search("resistor", limit=200, offset=n - 50)
        assert len(last) == 50
        assert db.search("resistor", limit=10, offset=n) == []
        # filters combine with FTS in the same query
        assert len(db.search("resistor", source="bulk", package="0603", limit=5,
                             offset=30_000)) == 5
        assert db.search("resistor", source="other", limit=5) == []
        # paging is stable: consecutive pages do not overlap
        a = {r.source_id for r in db.search("resistor", limit=100, offset=0)}
        b = {r.source_id for r in db.search("resistor", limit=100, offset=100)}
        assert len(a) == len(b) == 100 and not (a & b)
    finally:
        db.close()


def test_count_cache_shared_across_instances(tmp_path):
    from circuitforge.database import ComponentDB
    path = str(tmp_path / "c.db")
    a = ComponentDB(path)
    b = ComponentDB(path)
    try:
        a.upsert_many(_records(5))
        assert a.cached_count() == 5
        # a raw insert bypasses invalidation: the second instance must see the
        # cached value, proving the cache is shared at module level
        b.conn.execute("INSERT INTO components(source, source_id, mpn, name, updated_at) "
                       "VALUES ('raw', 'r1', 'RAW1', 'raw part', 0)")
        b.conn.commit()
        assert b.count() == 6
        assert b.cached_count() == 5
        assert b.cached_count(ttl_seconds=0) == 6
        # writes through the API invalidate it
        b.upsert_many(_records(3, source="more"))
        assert a.cached_count() == 9
        b.clear_source("more")
        assert a.cached_count() == 6
    finally:
        a.close()
        b.close()
