"""Security regressions: path traversal, secrets, admin bootstrap, tokens,
REST API error handling and limits.

Tests that need Flask call pytest.importorskip("flask") and run where the
``server`` extra is installed (CI).
"""

import json
import os
import re
import stat
import subprocess
import sys
import time

import pytest

from circuitforge import resources
from circuitforge.server import auth
from circuitforge.server import security
from circuitforge.server.security import (
    InsecureConfigError, LimitError, resolve_secret, check_tran, check_dc,
    check_ac, valid_sid, LoginThrottle)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STRONG = "s" * 48


# ---- resources.path (review finding 1) ------------------------------------

@pytest.mark.parametrize("name", [
    "../../../../proc/self/environ", "..", ".", "../README.md", "a/b.png",
    "..\\x.png", "/etc/passwd", "", "x\x00.png", "enlightec-ltd.png/",
    "../images/enlightec-ltd.png", "images/../enlightec-ltd.png",
])
def test_resources_path_refuses_traversal(name):
    assert resources.path(name) is None


def test_resources_path_finds_logos():
    for name in ("enlightec-ltd.png", "enlightec-ltd-circuit-forge.png"):
        p = resources.path(name)
        assert p and os.path.isfile(p) and os.path.basename(p) == name


# ---- package imports without Flask (review finding 13) -------------------

def test_server_auth_imports_without_flask():
    code = ("import sys; sys.modules['flask'] = None; sys.modules['flask_cors'] = None\n"
            "import circuitforge.server, circuitforge.server.auth, "
            "circuitforge.server.security\n"
            "from circuitforge.server.auth import encode, decode\n"
            "print(decode(encode({'sub': 'a', 'typ': 'access'}, 'k'), 'k')['sub'])\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "a"


# ---- tokens (review finding 8) -----------------------------------------------

def test_refresh_token_is_not_an_access_token():
    access, refresh = auth.issue_token_pair("alice", "admin", "k")
    assert auth.decode(access, "k", expected_typ="access")["sub"] == "alice"
    assert auth.decode(refresh, "k", expected_typ="refresh")["sub"] == "alice"
    with pytest.raises(ValueError):
        auth.decode(refresh, "k", expected_typ="access")
    with pytest.raises(ValueError):
        auth.decode(access, "k", expected_typ="refresh")


def test_token_tampering_and_alg_none_rejected():
    tok = auth.encode({"sub": "bob", "role": "user", "typ": "access"}, "k")
    h, p, s = tok.split(".")
    forged_body = auth._b64(json.dumps({"sub": "bob", "role": "admin", "typ": "access",
                                        "exp": int(time.time()) + 99}).encode())
    with pytest.raises(ValueError):
        auth.decode(f"{h}.{forged_body}.{s}", "k")
    none_header = auth._b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    with pytest.raises(ValueError):
        auth.decode(f"{none_header}.{p}.", "k")
    with pytest.raises(ValueError):
        auth.decode("garbage", "k")
    with pytest.raises(ValueError):
        auth.decode(auth.encode({"sub": "x"}, "k", ttl_seconds=-10), "k")


# ---- secrets (review finding 2) -------------------------------------------

@pytest.fixture
def no_secrets(monkeypatch):
    for k in ("CIRCUITFORGE_JWT_SECRET", "CIRCUITFORGE_SESSION_SECRET",
              "CIRCUITFORGE_DEV"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


@pytest.mark.parametrize("value", [None, "", "dev-secret-please-override",
                                   "please-override", "please-replace-me",
                                   "  please-replace-me  "])
def test_production_refuses_missing_or_placeholder_secret(no_secrets, value):
    if value is not None:
        no_secrets.setenv("CIRCUITFORGE_JWT_SECRET", value)
    with pytest.raises(InsecureConfigError):
        resolve_secret("CIRCUITFORGE_JWT_SECRET", {}, "JWT_SECRET")


def test_dev_mode_generates_random_secrets(no_secrets):
    no_secrets.setenv("CIRCUITFORGE_DEV", "1")
    a = resolve_secret("CIRCUITFORGE_JWT_SECRET", {}, "JWT_SECRET")
    b = resolve_secret("CIRCUITFORGE_JWT_SECRET", {}, "JWT_SECRET")
    assert len(a) >= 32 and a != b
    no_secrets.delenv("CIRCUITFORGE_DEV")
    c = resolve_secret("CIRCUITFORGE_JWT_SECRET", {"TESTING": True}, "JWT_SECRET")
    assert len(c) >= 32 and c not in security.PLACEHOLDER_SECRETS


def test_explicit_secret_wins(no_secrets):
    no_secrets.setenv("CIRCUITFORGE_JWT_SECRET", STRONG)
    assert resolve_secret("CIRCUITFORGE_JWT_SECRET", {}, "JWT_SECRET") == STRONG
    assert resolve_secret("CIRCUITFORGE_JWT_SECRET", {"JWT_SECRET": "x" * 40},
                          "JWT_SECRET") == "x" * 40


def test_deploy_files_have_no_placeholder_secret_defaults():
    for name in ("docker-compose.yml", "docker-compose.hub.yml", "k8s/deployment.yaml"):
        text = open(os.path.join(ROOT, name)).read()
        for ph in ("dev-secret-please-override", "please-override", "please-replace-me"):
            assert ph not in text, (name, ph)
    compose = open(os.path.join(ROOT, "docker-compose.yml")).read()
    assert "${CIRCUITFORGE_JWT_SECRET:?" in compose
    assert "${CIRCUITFORGE_SESSION_SECRET:?" in compose


def test_web_container_runs_gunicorn():
    ep = open(os.path.join(ROOT, "docker", "api-entrypoint.sh")).read()
    assert re.search(r"run_web\.py --prod", ep)
    dockerfile = open(os.path.join(ROOT, "Dockerfile")).read()
    assert 'licenses="GPL-3.0-or-later"' in dockerfile


def test_dev_launchers_bind_loopback():
    for name in ("run_cloud.py", "run_web.py"):
        text = open(os.path.join(ROOT, name)).read()
        assert 'os.environ.get("HOST", "127.0.0.1")' in text, name


# ---- admin bootstrap (review finding 2) -------------------------------------

def test_first_admin_gets_random_password_printed_once(tmp_path, monkeypatch):
    monkeypatch.delenv("CIRCUITFORGE_ADMIN_PASSWORD", raising=False)
    path = str(tmp_path / "users.json")
    printed = []
    pw = auth.ensure_admin_user(path, announce=lambda m, **k: printed.append(m))
    assert pw and len(pw) >= 16 and pw != "admin"
    assert len(printed) == 1 and pw in printed[0]
    users = auth.load_users(path)
    assert list(users) == ["admin"]
    assert users["admin"]["role"] == "admin"
    assert users["admin"]["must_change_password"] is True
    assert auth.verify_password(users, "admin", pw)
    assert not auth.verify_password(users, "admin", "admin")
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # second start: nothing created, nothing printed
    assert auth.ensure_admin_user(path, announce=lambda m, **k: printed.append(m)) is None
    assert len(printed) == 1


def test_first_admin_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CIRCUITFORGE_ADMIN_PASSWORD", "a-long-chosen-password")
    path = str(tmp_path / "users.json")
    printed = []
    assert auth.ensure_admin_user(path, announce=lambda m, **k: printed.append(m)) is None
    users = auth.load_users(path)
    assert auth.verify_password(users, "admin", "a-long-chosen-password")
    assert "must_change_password" not in users["admin"]
    assert printed == []


def test_existing_user_store_untouched(tmp_path):
    path = str(tmp_path / "users.json")
    auth.save_users({"carol": auth.create_user("carol", "pw-carol-123")}, path)
    assert auth.ensure_admin_user(path, announce=None) is None
    assert list(auth.load_users(path)) == ["carol"]


def test_validate_new_user():
    assert auth.validate_new_user("dave", "longenough", "user") is None
    assert auth.validate_new_user("dave", "longenough", "admin") is None
    assert auth.validate_new_user("dave", "longenough", "root")
    assert auth.validate_new_user("dave", "short", "user")
    assert auth.validate_new_user("../x", "longenough", "user")
    assert auth.validate_new_user("", "longenough", "user")


# ---- limits (review finding 10) ---------------------------------------------

def test_simulation_limits():
    assert check_tran(5e-3, 10e-6) == (5e-3, 10e-6, 0.0)
    for args in ((1e-3, 0), (1e-3, -1e-6), (1.0, 1e-9), (0, 1e-6),
                 (float("nan"), 1e-6), (float("inf"), 1e-3), (1e-3, 1e-6, 2e-3)):
        with pytest.raises(LimitError):
            check_tran(*args)
    assert check_dc(0, 5, 0.1)[2] == 0.1
    for args in ((0, 5, 0), (0, 5, -0.1), (0, 1e6, 1e-3)):
        with pytest.raises(LimitError):
            check_dc(*args)
    assert check_ac(10, 1e5, 20) == (10.0, 1e5, 20)
    for args in ((0, 1e5, 20), (1e5, 10, 20), (10, 1e5, 0), (10, 1e5, 10**6),
                 (1e-300, 1e300, 1000), (10, 1e5, "x")):
        with pytest.raises(LimitError):
            check_ac(*args)


def test_valid_sid():
    assert valid_sid("0123456789abcdef0123456789abcdef")
    for bad in (None, "", "../..", "0123456789ABCDEF0123456789ABCDEF",
                "0123456789abcdef0123456789abcde", "0123456789abcdef0123456789abcdef0",
                "0123456789abcdef/123456789abcdef", 12345):
        assert not valid_sid(bad)


def test_login_throttle():
    t = LoginThrottle(max_failures=3, window=60)
    for _ in range(3):
        assert not t.blocked("ip:1")
        t.failure("ip:1")
    assert t.blocked("ip:1") and not t.blocked("ip:2")
    t.success("ip:1")
    assert not t.blocked("ip:1")


# ======================= REST API (needs Flask) ==============================

ADMIN_PW = "admin-password-1"
BOB_PW = "bob-password-1"


@pytest.fixture
def api(tmp_path, monkeypatch):
    pytest.importorskip("flask")
    pytest.importorskip("flask_cors")
    users_file = str(tmp_path / "users.json")
    monkeypatch.setattr(auth, "DEFAULT_USERS_FILE", users_file)
    monkeypatch.setenv("CIRCUITFORGE_DATA_DIR", str(tmp_path))
    auth.save_users({"admin": auth.create_user("admin", ADMIN_PW, role="admin"),
                     "bob": auth.create_user("bob", BOB_PW, role="user")})
    from circuitforge.server.api import create_app
    app = create_app({"TESTING": True, "JWT_SECRET": STRONG})
    return app.test_client()


def _login(client, user="admin", pw=ADMIN_PW):
    r = client.post("/api/v1/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_api_refuses_to_start_without_secret(tmp_path, no_secrets):
    pytest.importorskip("flask")
    pytest.importorskip("flask_cors")
    no_secrets.setattr(auth, "DEFAULT_USERS_FILE", str(tmp_path / "users.json"))
    no_secrets.setenv("CIRCUITFORGE_ADMIN_PASSWORD", "x-long-password")
    from circuitforge.server.api import create_app
    with pytest.raises(InsecureConfigError):
        create_app()
    no_secrets.setenv("CIRCUITFORGE_JWT_SECRET", "dev-secret-please-override")
    with pytest.raises(InsecureConfigError):
        create_app()
    no_secrets.setenv("CIRCUITFORGE_JWT_SECRET", STRONG)
    app = create_app()
    assert app.config["JWT_SECRET"] == STRONG
    assert app.config["MAX_CONTENT_LENGTH"] > 0
    no_secrets.delenv("CIRCUITFORGE_JWT_SECRET")
    no_secrets.setenv("CIRCUITFORGE_DEV", "1")
    assert len(create_app().config["JWT_SECRET"]) >= 32


def test_api_refresh_token_rejected_as_access(api):
    toks = _login(api)
    r = api.get("/api/v1/library", headers=_hdr(toks["refresh_token"]))
    assert r.status_code == 401
    r = api.post("/api/v1/auth/refresh", json={"refresh_token": toks["access_token"]})
    assert r.status_code == 401
    r = api.post("/api/v1/auth/refresh", json={"refresh_token": toks["refresh_token"]})
    assert r.status_code == 200
    assert api.get("/api/v1/auth/me",
                   headers=_hdr(r.get_json()["access_token"])).status_code == 200


def test_api_register_does_not_overwrite_and_validates_role(api):
    admin = _login(api)["access_token"]
    r = api.post("/api/v1/auth/register", headers=_hdr(admin),
                 json={"username": "admin", "password": "new-admin-pass", "role": "admin"})
    assert r.status_code == 409
    assert auth.verify_password(auth.load_users(), "admin", ADMIN_PW)
    r = api.post("/api/v1/auth/register", headers=_hdr(admin),
                 json={"username": "eve", "password": "eve-password", "role": "superuser"})
    assert r.status_code == 400
    r = api.post("/api/v1/auth/register", headers=_hdr(admin),
                 json={"username": "eve", "password": "eve-password"})
    assert r.status_code == 201 and r.get_json()["role"] == "user"
    bob = _login(api, "bob", BOB_PW)["access_token"]
    r = api.post("/api/v1/auth/register", headers=_hdr(bob),
                 json={"username": "mallory", "password": "mallory-pass"})
    assert r.status_code == 403


def test_api_http_errors_keep_their_status(api):
    r = api.get("/api/v1/no-such-endpoint")
    assert r.status_code == 404 and r.is_json
    r = api.get("/api/v1/auth/login")
    assert r.status_code == 405
    tok = _login(api)["access_token"]
    r = api.post("/api/v1/simulate/tran", headers=_hdr(tok), data="{not json",
                 content_type="application/json")
    assert r.status_code == 400


def test_api_missing_fields_are_400(api):
    tok = _login(api)["access_token"]
    deck = "RC\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1u\n.end\n"
    for url, body, field in (
            ("/api/v1/simulate/tran", {"deck": deck, "dt": "10u"}, "tstop"),
            ("/api/v1/simulate/tran", {"tstop": "1m", "dt": "10u"}, "deck"),
            ("/api/v1/simulate/dc", {"deck": deck, "start": 0, "stop": 1, "step": 0.1},
             "source"),
            ("/api/v1/simulate/ac", {"deck": deck, "fstop": "1k"}, "fstart")):
        r = api.post(url, headers=_hdr(tok), json=body)
        assert r.status_code == 400, (url, r.get_json())
        assert field in r.get_json()["message"]


def test_api_simulation_limits(api):
    tok = _login(api)["access_token"]
    deck = "RC\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1u\n.end\n"
    cases = (
        ("/api/v1/simulate/tran", {"deck": deck, "tstop": "1m", "dt": "0"}),
        ("/api/v1/simulate/tran", {"deck": deck, "tstop": "1", "dt": "1n"}),
        ("/api/v1/simulate/tran", {"deck": deck, "tstop": "1m", "dt": "-1u"}),
        ("/api/v1/simulate/dc", {"deck": deck, "source": "V1", "start": 0, "stop": 1,
                                 "step": 0}),
        ("/api/v1/simulate/dc", {"deck": deck, "source": "V1", "start": 0, "stop": 1e6,
                                 "step": 1e-3}),
        ("/api/v1/simulate/ac", {"deck": deck, "fstart": "1", "fstop": "1G",
                                 "ppd": 100000}),
    )
    for url, body in cases:
        r = api.post(url, headers=_hdr(tok), json=body)
        assert r.status_code == 400, (url, body, r.get_json())
    r = api.post("/api/v1/simulate/tran", headers=_hdr(tok),
                 json={"deck": deck, "tstop": "5m", "dt": "10u"})
    assert r.status_code == 200
    assert "warnings" in r.get_json()


def test_api_ac_deck_has_signal(api):
    tok = _login(api)["access_token"]
    deck = "RC\nV1 in 0 AC 1\nR1 in out 1k\nC1 out 0 100N\n.end\n"
    r = api.post("/api/v1/simulate/ac", headers=_hdr(tok),
                 json={"deck": deck, "fstart": "10", "fstop": "100k", "ppd": 10})
    assert r.status_code == 200
    assert abs(r.get_json()["waveforms"]["in"][0]) == pytest.approx(1.0, abs=1e-6)


def test_api_internal_errors_are_generic(api, monkeypatch):
    import circuitforge.server.api as api_mod

    def boom(deck):
        raise RuntimeError("/etc/secret-internal-detail")
    monkeypatch.setattr(api_mod, "_parse_deck", boom)
    tok = _login(api)["access_token"]
    r = api.post("/api/v1/simulate/op", headers=_hdr(tok), data="t\nR1 a 0 1\n",
                 content_type="text/plain")
    assert r.status_code == 500
    assert "secret-internal-detail" not in r.get_data(as_text=True)


def test_api_request_size_limit(api):
    tok = _login(api)["access_token"]
    api.application.config["MAX_CONTENT_LENGTH"] = 1024
    r = api.post("/api/v1/simulate/op", headers=_hdr(tok), data="*" * 4096,
                 content_type="text/plain")
    assert r.status_code == 413


def test_api_login_throttle(api):
    for _ in range(10):
        r = api.post("/api/v1/auth/login", json={"username": "bob", "password": "nope"})
        assert r.status_code == 401
    r = api.post("/api/v1/auth/login", json={"username": "bob", "password": BOB_PW})
    assert r.status_code == 429


def test_api_forced_password_change(tmp_path, monkeypatch, capsys):
    pytest.importorskip("flask")
    pytest.importorskip("flask_cors")
    monkeypatch.setattr(auth, "DEFAULT_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.delenv("CIRCUITFORGE_ADMIN_PASSWORD", raising=False)
    from circuitforge.server.api import create_app
    client = create_app({"TESTING": True, "JWT_SECRET": STRONG}).test_client()
    out = capsys.readouterr().out
    pw = re.search(r"password: (\S+)", out).group(1)
    assert client.post("/api/v1/auth/login",
                       json={"username": "admin", "password": "admin"}).status_code == 401
    body = _login(client, "admin", pw)
    assert body["must_change_password"] is True
    tok = body["access_token"]
    assert client.get("/api/v1/library", headers=_hdr(tok)).status_code == 403
    r = client.post("/api/v1/auth/change-password", headers=_hdr(tok),
                    json={"old_password": pw, "new_password": "a-new-password"})
    assert r.status_code == 200
    new_tok = r.get_json()["access_token"]
    assert client.get("/api/v1/library", headers=_hdr(new_tok)).status_code == 200
    assert _login(client, "admin", "a-new-password")["must_change_password"] is False
