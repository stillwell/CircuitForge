"""Locate bundled resource files (logos, banners, icons).

Searches in order:
  1) the package's installed resource dir (circuitforge/_resources/)
  2) the project root's images/ directory (development checkout)
  3) /opt/circuitforge/images/ (systemd install layout)
"""

import os


_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_SEARCH_PATHS = [
    os.path.join(_PKG_DIR, "_resources"),
    os.path.join(_PKG_DIR, "..", "images"),
    "/opt/circuitforge/images",
]


def _safe_name(name):
    """A bare file name: no directory parts, no '..', no NUL."""
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or "\x00" in name or ".." in name:
        return False
    if os.path.isabs(name) or os.path.basename(name) != name:
        return False
    return True


def path(name):
    """Return the absolute path of resource `name`, or None if missing.

    Only bare file names are accepted; anything with a path separator or
    '..' returns None, and the result is checked to stay inside the
    resource directory it was found in.
    """
    if not _safe_name(name):
        return None
    for d in _SEARCH_PATHS:
        base = os.path.realpath(d)
        p = os.path.realpath(os.path.join(base, name))
        if os.path.dirname(p) != base:
            continue
        if os.path.isfile(p):
            return p
    return None


def banner():
    return path("enlightec-ltd-circuit-forge.png")


def company_logo():
    return path("enlightec-ltd.png")
