"""Security settings shared by the REST API and the web portal.

Stdlib only, so it can be imported without Flask.

Production vs development
-------------------------
Both apps refuse to start in production when a required secret is unset
or still one of the published placeholder strings. Development mode —
``CIRCUITFORGE_DEV=1`` in the environment, or ``TESTING`` / ``DEV`` /
``DEBUG`` set in the app config passed to ``create_app`` — instead
generates a random secret for the life of the process (sessions and tokens
then do not survive a restart or span several workers).
"""

import logging
import os
import re
import secrets
import threading
import time


# Strings that have shipped as defaults in compose files, manifests or code.
PLACEHOLDER_SECRETS = {
    "", "dev-secret-please-override", "please-override", "please-replace-me",
    "please-replace-me-too", "change-me", "changeme", "secret", "set me",
    "set-me",
}

MIN_SECRET_WARN_LENGTH = 32

log = logging.getLogger("circuitforge.security")


class InsecureConfigError(RuntimeError):
    """Raised when a production app would start with an unsafe setting."""


def _truthy(v):
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def is_dev_mode(config=None):
    """True when running in explicit development / testing mode."""
    if _truthy(os.environ.get("CIRCUITFORGE_DEV", "")):
        return True
    config = config or {}
    return any(bool(config.get(k)) for k in ("TESTING", "DEV", "DEBUG"))


def is_placeholder(value):
    return value is None or str(value).strip().lower() in PLACEHOLDER_SECRETS


def resolve_secret(env_name, config=None, config_key=None, logger=None):
    """Return the secret to use for `env_name`.

    Order: explicit value in `config[config_key]`, then the environment.
    In production an unset/placeholder value raises InsecureConfigError; in
    development a random value is generated instead.
    """
    logger = logger or log
    config = config or {}
    value = config.get(config_key) if config_key else None
    if is_placeholder(value):
        value = os.environ.get(env_name)
    if not is_placeholder(value):
        if len(str(value)) < MIN_SECRET_WARN_LENGTH:
            logger.warning("%s is shorter than %d characters; use a long random "
                           "value (e.g. `openssl rand -hex 32`).",
                           env_name, MIN_SECRET_WARN_LENGTH)
        return str(value)
    if is_dev_mode(config):
        logger.warning("%s is not set: development mode, using a random "
                       "per-process value.", env_name)
        return secrets.token_hex(32)
    raise InsecureConfigError(
        f"{env_name} is not set (or is a published placeholder). Set it to a long "
        f"random value, e.g. `export {env_name}=$(openssl rand -hex 32)`, or set "
        f"CIRCUITFORGE_DEV=1 for local development.")


def max_content_length():
    """Request-size cap in bytes (env CIRCUITFORGE_MAX_UPLOAD_MB, default 16)."""
    try:
        mb = float(os.environ.get("CIRCUITFORGE_MAX_UPLOAD_MB", "16"))
    except ValueError:
        mb = 16.0
    return int(max(mb, 0.1) * 1024 * 1024)


# ---- simulation limits --------------------------------------------------

MAX_SIM_POINTS = 200_000
MAX_AC_PPD = 1000


class LimitError(ValueError):
    """User input outside the allowed simulation range (-> HTTP 400)."""


def _finite(name, v):
    import math
    if v is None or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
        raise LimitError(f"{name} must be a finite number")
    return float(v)


def check_tran(tstop, dt, tstart=0.0, max_points=MAX_SIM_POINTS):
    tstop = _finite("tstop", tstop)
    dt = _finite("dt", dt)
    tstart = _finite("tstart", tstart)
    if dt <= 0:
        raise LimitError("dt must be greater than 0")
    if tstop <= tstart:
        raise LimitError("tstop must be greater than tstart")
    if tstart < 0:
        raise LimitError("tstart must not be negative")
    points = (tstop - tstart) / dt
    if points > max_points:
        raise LimitError(f"transient would need {points:.0f} points; the limit is "
                         f"{max_points} (increase dt or shorten tstop)")
    return tstop, dt, tstart


def check_dc(start, stop, step, max_points=MAX_SIM_POINTS):
    start = _finite("start", start)
    stop = _finite("stop", stop)
    step = _finite("step", step)
    if step == 0:
        raise LimitError("step must not be 0")
    if (stop - start) * step < 0:
        raise LimitError("step must go from start towards stop")
    points = abs(stop - start) / abs(step) + 1
    if points > max_points:
        raise LimitError(f"DC sweep would need {points:.0f} points; the limit is "
                         f"{max_points}")
    return start, stop, step


def check_ac(fstart, fstop, ppd, max_points=MAX_SIM_POINTS):
    import math
    fstart = _finite("fstart", fstart)
    fstop = _finite("fstop", fstop)
    try:
        ppd = int(ppd)
    except (TypeError, ValueError):
        raise LimitError("ppd must be an integer")
    if fstart <= 0:
        raise LimitError("fstart must be greater than 0")
    if fstop < fstart:
        raise LimitError("fstop must not be below fstart")
    if not 1 <= ppd <= MAX_AC_PPD:
        raise LimitError(f"ppd must be between 1 and {MAX_AC_PPD}")
    points = math.log10(fstop / fstart) * ppd + 1
    if points > max_points:
        raise LimitError(f"AC sweep would need {points:.0f} points; the limit is "
                         f"{max_points}")
    return fstart, fstop, ppd


# ---- session ids --------------------------------------------------------

_SID_RE = re.compile(r"^[0-9a-f]{32}$")


def valid_sid(sid):
    return isinstance(sid, str) and bool(_SID_RE.match(sid))


# ---- login throttling ---------------------------------------------------

class LoginThrottle:
    """In-process failed-login limiter (per client address and user name).

    After `max_failures` failures inside `window` seconds, further attempts
    for that key are refused until the window has passed. Per process only:
    with several workers the effective limit is multiplied by the worker
    count, which still turns an online password guess into a slow one.
    """

    def __init__(self, max_failures=10, window=300):
        self.max_failures = max_failures
        self.window = window
        self._fail = {}
        self._lock = threading.Lock()

    def _prune(self, key, now):
        lst = [t for t in self._fail.get(key, []) if now - t < self.window]
        if lst:
            self._fail[key] = lst
        else:
            self._fail.pop(key, None)
        return lst

    def blocked(self, *keys):
        now = time.time()
        with self._lock:
            return any(len(self._prune(k, now)) >= self.max_failures for k in keys)

    def failure(self, *keys):
        now = time.time()
        with self._lock:
            for k in keys:
                self._fail.setdefault(k, []).append(now)
            if len(self._fail) > 10_000:          # bound memory
                for k in list(self._fail)[:5000]:
                    self._fail.pop(k, None)

    def success(self, *keys):
        with self._lock:
            for k in keys:
                self._fail.pop(k, None)
