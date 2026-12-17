"""Newton-Raphson solve of an MNA system with nonlinear devices.

The linear part of the circuit (resistors, sources, companion models of
capacitors and inductors for the present time step) is stamped once; each
Newton iteration copies it and adds the linearised nonlinear devices.

Convergence aids, in the order SPICE uses them:
  1. junction limiting inside each device (pnjlim / fetlim / limvds);
  2. gmin stepping: a conductance from every node to ground, reduced by
     decades from 1e-2 S to zero, each stage starting from the last;
  3. source stepping: all independent sources ramped up from 10 %.
"""

import numpy as np


class ConvergenceInfo(dict):
    """Details of a nonlinear solve: converged, iterations, method."""


def _solve(G, I):
    try:
        return np.linalg.solve(G, I)
    except np.linalg.LinAlgError:
        sol, *_ = np.linalg.lstsq(G, I, rcond=None)
        return sol


def nonlinear_devices(netlist):
    return [c for c in netlist.components if getattr(c, "is_nonlinear", False)]


def reset_limits(devices):
    for d in devices:
        if hasattr(d, "reset_limits"):
            d.reset_limits()


def newton(builder, base, devices, x0, gmin=0.0, source_scale=1.0,
           max_iter=100, reltol=1e-6, vntol=1e-6, abstol=1e-9):
    """Iterate from x0. `base` is a StampingContext with the linear part.
    Returns (x, converged, iterations)."""
    n = builder.n_nodes
    x = np.array(x0, dtype=float, copy=True)
    I0 = base.I * source_scale if source_scale != 1.0 else base.I
    for it in range(1, max_iter + 1):
        ctx = base.copy()
        if source_scale != 1.0:
            ctx.I = I0.copy()
            ctx.E = ctx.I
        for d in devices:
            builder.stamp_one(ctx, d, lambda d=d: d.stamp_nonlinear(ctx, x))
        if gmin:
            idx = np.arange(n)
            ctx.G[idx, idx] += gmin
        new = _solve(ctx.G, ctx.I).real
        dx = np.abs(new - x)
        tol_v = reltol * np.maximum(np.abs(new), np.abs(x)) + vntol
        tol_i = reltol * np.maximum(np.abs(new), np.abs(x)) + abstol
        ok = bool(np.all(dx[:n] <= tol_v[:n]) and np.all(dx[n:] <= tol_i[n:]))
        x = new
        limited = any(getattr(d, "_limited", False) for d in devices)
        if ok and not limited and it > 1:
            return x, True, it
    return x, False, max_iter


def solve_operating_point(builder, base, devices, x0=None):
    """Full DC solve with gmin and source stepping. Returns (x, info)."""
    size = builder.n_nodes + builder.n_extra
    x0 = np.zeros(size) if x0 is None else x0
    total = 0
    reset_limits(devices)
    x, ok, its = newton(builder, base, devices, x0)
    total += its
    if ok:
        return x, ConvergenceInfo(converged=True, iterations=total, method="newton")

    # gmin stepping
    reset_limits(devices)
    xg = np.zeros(size)
    good = True
    for gmin in [1e-2, 1e-3, 1e-4, 1e-5, 1e-6, 1e-7, 1e-8, 1e-9, 1e-10, 1e-11, 1e-12, 0.0]:
        xg, ok, its = newton(builder, base, devices, xg, gmin=gmin, max_iter=200)
        total += its
        if not ok:
            good = False
            break
    if good:
        return xg, ConvergenceInfo(converged=True, iterations=total, method="gmin stepping")

    # source stepping
    reset_limits(devices)
    xs = np.zeros(size)
    good = True
    for scale in np.linspace(0.1, 1.0, 10):
        xs, ok, its = newton(builder, base, devices, xs, source_scale=float(scale), max_iter=200)
        total += its
        if not ok:
            good = False
            break
    if good:
        return xs, ConvergenceInfo(converged=True, iterations=total, method="source stepping")
    return x, ConvergenceInfo(converged=False, iterations=total, method="none")
