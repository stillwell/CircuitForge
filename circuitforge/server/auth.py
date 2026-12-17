"""JWT auth helpers — HMAC-SHA256, access + refresh tokens — and the user store.

Stdlib only (no PyJWT dependency) so the server can run on minimal images,
and so this module imports without Flask.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import time
from functools import wraps


VALID_ROLES = ("user", "admin")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
MIN_PASSWORD_LENGTH = 8

log = logging.getLogger("circuitforge.auth")


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(s):
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def encode(payload, secret, ttl_seconds=3600):
    header = {"alg": "HS256", "typ": "JWT"}
    body = dict(payload)
    body["iat"] = int(time.time())
    body["exp"] = body["iat"] + ttl_seconds
    h = _b64(json.dumps(header, separators=(",", ":")).encode())
    p = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    return f"{h}.{p}.{_b64(sig)}"


def decode(token, secret, expected_typ=None):
    """Verify and return a token's claims. Raises ValueError when invalid.

    With `expected_typ` ("access" / "refresh") the token's `typ` claim must
    match, so a refresh token can't be used as an access token.
    """
    if not isinstance(token, str):
        raise ValueError("malformed token")
    try:
        h, p, sig = token.split(".")
    except ValueError:
        raise ValueError("malformed token")
    try:
        header = json.loads(_b64decode(h))
        sig_bytes = _b64decode(sig)
    except (ValueError, TypeError):
        raise ValueError("malformed token")
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("unsupported token algorithm")
    expected = hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, sig_bytes):
        raise ValueError("bad signature")
    try:
        payload = json.loads(_b64decode(p))
    except (ValueError, TypeError):
        raise ValueError("malformed token")
    if not isinstance(payload, dict):
        raise ValueError("malformed token")
    if payload.get("exp", 0) < time.time():
        raise ValueError("expired")
    if expected_typ is not None and payload.get("typ") != expected_typ:
        raise ValueError(f"not an {expected_typ} token" if expected_typ == "access"
                         else f"not a {expected_typ} token")
    return payload


def _auth(allow_password_change):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kw):
            from flask import request, current_app, jsonify, g
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                return jsonify({"error": "missing bearer token"}), 401
            token = auth[len("Bearer "):]
            try:
                g.claims = decode(token, current_app.config["JWT_SECRET"],
                                  expected_typ="access")
            except ValueError as e:
                return jsonify({"error": f"invalid token: {e}"}), 401
            if g.claims.get("pwchange") and not allow_password_change:
                return jsonify({"error": "password change required",
                                "change_password": "/api/v1/auth/change-password"}), 403
            return f(*args, **kw)
        return wrapper
    return deco


def require_auth(f):
    """Flask decorator — requires `Authorization: Bearer <access token>`."""
    return _auth(False)(f)


def require_auth_allow_password_change(f):
    """Like require_auth, but also accepts tokens issued while the account
    still has to change its password (for the change-password endpoint)."""
    return _auth(True)(f)


def issue_token_pair(subject, role, secret, access_ttl=3600, extra=None):
    claims = {"sub": subject, "role": role}
    if extra:
        claims.update(extra)
    access = encode(dict(claims, typ="access"), secret, access_ttl)
    refresh = encode(dict(claims, typ="refresh"), secret, 30 * 86400)
    return access, refresh


# ---- user store --------------------------------------------------------

def _default_users_file():
    data_dir = os.environ.get("CIRCUITFORGE_DATA_DIR")
    if data_dir:
        return os.path.join(data_dir, "users.json")
    return os.path.join(os.path.dirname(__file__), "..", "..", "data", "users.json")


DEFAULT_USERS_FILE = _default_users_file()


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000).hex()


def load_users(path=None):
    path = path or DEFAULT_USERS_FILE
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def _write_atomic(users, path, exclusive=False):
    """Write users.json via a temp file + rename (or link, when `exclusive`).

    With exclusive=True the call fails with FileExistsError if the file
    already exists, so concurrent first starts can't both create it.
    """
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".users-", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        if exclusive:
            os.link(tmp, path)           # atomic, fails if path exists
        else:
            os.replace(tmp, path)
            tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def save_users(users, path=None):
    _write_atomic(users, path or DEFAULT_USERS_FILE)


def verify_password(users, username, password):
    rec = users.get(username) if isinstance(username, str) else None
    if not rec or not isinstance(password, str):
        # spend the same time as a real check so user names can't be probed
        _hash(password if isinstance(password, str) else "", b"\0" * 16)
        return False
    salt = bytes.fromhex(rec["salt"])
    return hmac.compare_digest(rec["pwhash"], _hash(password, salt))


def create_user(username, password, role="user", must_change_password=False):
    salt = os.urandom(16)
    rec = {"salt": salt.hex(), "pwhash": _hash(password, salt), "role": role}
    if must_change_password:
        rec["must_change_password"] = True
    return rec


def validate_new_user(username, password, role):
    """Return an error message, or None when the new account is acceptable."""
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        return "username must be 1-64 characters of letters, digits, _ . @ -"
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        return f"password must be at least {MIN_PASSWORD_LENGTH} characters"
    if role not in VALID_ROLES:
        return f"role must be one of {', '.join(VALID_ROLES)}"
    return None


def set_password(username, new_password, path=None):
    users = load_users(path)
    if username not in users:
        raise KeyError(username)
    role = users[username].get("role", "user")
    users[username] = create_user(username, new_password, role=role)
    save_users(users, path)


def ensure_admin_user(path=None, logger=None, announce=print):
    """Create the first admin account if the user store is empty.

    The password comes from CIRCUITFORGE_ADMIN_PASSWORD, or is generated
    at random and printed once (stdout and the log). A generated password
    must be changed at first login. Returns the generated password, or
    None if nothing was created.
    """
    logger = logger or log
    path = path or DEFAULT_USERS_FILE
    if load_users(path):
        return None
    env_pw = os.environ.get("CIRCUITFORGE_ADMIN_PASSWORD")
    generated = not env_pw
    password = env_pw or secrets.token_urlsafe(18)
    users = {"admin": create_user("admin", password, role="admin",
                                  must_change_password=generated)}
    try:
        _write_atomic(users, path, exclusive=True)
    except FileExistsError:
        return None                       # another worker created it first
    except OSError:
        # filesystems without hard links: fall back to O_EXCL creation
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2)
    if generated:
        msg = ("CircuitForge: created the first admin account.\n"
               f"    username: admin\n    password: {password}\n"
               "This password is shown only once and must be changed at first login.")
        if announce:
            announce(msg, flush=True)
        logger.warning("Created first admin account 'admin' with a generated "
                       "password (printed once on stdout).")
        return password
    logger.warning("Created first admin account 'admin' from "
                   "CIRCUITFORGE_ADMIN_PASSWORD.")
    return None
