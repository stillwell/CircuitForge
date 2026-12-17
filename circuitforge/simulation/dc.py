"""DC analyses: operating point and parameter sweep.

For circuits with nonlinear devices we run Newton-Raphson iteration with
Gmin stepping for convergence aid.
"""

import numpy as np
from .mna import MNABuilder
from .newton import nonlinear_devices, solve_operating_point, ConvergenceInfo


def _has_nonlinear(netlist):
    for c in netlist.components:
        if getattr(c, "is_nonlinear", False):
            return True
    return False


def _solve_linear(netlist):
    builder = MNABuilder(netlist)
    ctx = builder.build()
    sol = builder.solve(ctx)
    return builder, sol


def _linear_part(builder):
    """Stamp everything except the nonlinear devices."""
    return builder.build(only=lambda c: not getattr(c, "is_nonlinear", False))


def _solve_nonlinear(netlist, max_iter=100, tol=1e-6):
    """Newton-Raphson with junction limiting, then gmin and source stepping
    if plain Newton does not converge. Returns (builder, x, info)."""
    builder = MNABuilder(netlist)
    devices = nonlinear_devices(netlist)
    base = _linear_part(builder)
    x, info = solve_operating_point(builder, base, devices)
    # One last evaluation at the solution so every device's small-signal
    # parameters (used by AC analysis) belong to the operating point.
    ctx = base.copy()
    for d in devices:
        builder.stamp_one(ctx, d, lambda d=d: d.stamp_nonlinear(ctx, x))
    return builder, x, info


def dc_operating_point_info(netlist):
    """Like dc_operating_point() but also returns convergence details:
    ({net: volts}, {"converged": bool, "iterations": int, "method": str})."""
    if _has_nonlinear(netlist):
        builder, sol, info = _solve_nonlinear(netlist)
    else:
        builder, sol = _solve_linear(netlist)
        info = ConvergenceInfo(converged=True, iterations=1, method="linear")
    return builder.unpack(sol), info


def dc_operating_point(netlist):
    """Compute the DC operating point. Returns {net_name: voltage}."""
    op, _info = dc_operating_point_info(netlist)
    return op


def dc_sweep(netlist, source_ref, start, stop, step):
    """Sweep a DC source and record node voltages at each step.

    Returns (sweep_values, results) where results[i] is the op-point dict
    at sweep_values[i].
    """
    src = netlist.get(source_ref)
    if src is None:
        raise ValueError(f"source {source_ref!r} not found in netlist")
    if not hasattr(src, "dc_value"):
        raise ValueError(f"{source_ref} does not support DC sweep")
    orig = src.dc_value
    xs = np.arange(start, stop + step / 2, step)
    results = []
    try:
        for v in xs:
            src.dc_value = float(v)
            results.append(dc_operating_point(netlist))
    finally:
        src.dc_value = orig
    return xs, results
