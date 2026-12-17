"""REST API server for CircuitForge.

Flask is imported lazily, so the stdlib-only helpers
(``circuitforge.server.auth``, ``circuitforge.server.security``) work
without the ``server`` extra installed.
"""

__all__ = ["create_app", "run"]


def create_app(config=None):
    from .api import create_app as _create_app
    return _create_app(config)


def run(*args, **kwargs):
    from .api import run as _run
    return _run(*args, **kwargs)
