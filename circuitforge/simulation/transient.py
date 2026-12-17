"""Transient (time-domain) analysis.

Reactive elements use companion models: backward Euler (method='be',
first order, very stable) or trapezoidal (method='trap', second order).

At each time step the sources are set to the new time, the linear part of
the circuit (with the companion models for this step) is stamped once, and
diodes and transistors are solved by Newton-Raphson starting from the
previous step's solution. If Newton does not converge the step is split
into smaller sub-steps (down to 1/64 of dt) before the result is accepted
as is; the number of such steps is reported in `info`.

By default the circuit starts from rest (capacitors discharged, inductor
currents zero, like SPICE's UIC) unless `initial` gives node voltages, or
`start_from_op=True` asks for the DC operating point as the start.
"""

import copy

import numpy as np
from .mna import MNABuilder
from .newton import nonlinear_devices, reset_limits, newton


def _stamp_linear(dt, method, prev):
    def cb(ctx, comp):
        if getattr(comp, "is_nonlinear", False):
            if hasattr(comp, "stamp_transient"):
                comp.stamp_transient(ctx, dt, prev)
            return
        if hasattr(comp, "stamp_transient_method"):
            comp.stamp_transient_method(ctx, dt, prev, method)
        elif hasattr(comp, "stamp_transient"):
            comp.stamp_transient(ctx, dt, prev)
        else:
            comp.stamp(ctx)
    return cb


def _snapshot(netlist):
    return [(c, {k: copy.copy(v) for k, v in c.__dict__.items() if k.startswith("_")})
            for c in netlist.components]


def _restore(snap):
    for c, d in snap:
        c.__dict__.update({k: copy.copy(v) for k, v in d.items()})


def _set_time(netlist, t):
    for c in netlist.components:
        if hasattr(c, "update_source"):
            c.update_source(None, t)


def transient_analysis(netlist, t_start, t_stop, dt, method="be",
                       initial=None, progress=None, info=None,
                       start_from_op=False):
    """Run a transient simulation.

    Parameters
    ----------
    netlist : Netlist
    t_start, t_stop : floats (seconds)
    dt : timestep (seconds)
    method : 'be' (backward Euler) or 'trap' (trapezoidal)
    initial : optional dict {net_name: voltage} for initial conditions
    progress : optional callable(fraction, t) for UI hookup
    info : optional dict, filled with {"nonconverged_steps": n, "substeps": n}
    start_from_op : start from the DC operating point instead of rest

    Returns
    -------
    times : array of timestamps
    waveforms : dict {net_name: array of values}
    """
    builder = MNABuilder(netlist)
    times = np.arange(t_start, t_stop + dt / 2, dt)
    waveforms = {name: np.zeros(len(times)) for name in builder.node_map}
    devices = nonlinear_devices(netlist)
    size = builder.n_nodes + builder.n_extra

    if start_from_op and initial is None:
        from .dc import dc_operating_point
        _set_time(netlist, t_start)
        initial = {k: float(np.real(v)) for k, v in dc_operating_point(netlist).items()}

    # init companion state on reactive components
    for c in netlist.components:
        if hasattr(c, "init_transient"):
            c.init_transient(dt, initial or {})

    prev_sol = np.zeros(size)
    if initial:
        for name, v in initial.items():
            if name in builder.node_map:
                prev_sol[builder.node_map[name]] = v
    reset_limits(devices)
    stats = {"nonconverged_steps": 0, "substeps": 0}

    def solve_step(t, h, prev):
        """Solve the circuit at time t, a step h after the stored state.
        Returns (solution, converged)."""
        _set_time(netlist, t)
        base = builder.build(callback=_stamp_linear(h, method, prev))
        if not devices:
            return builder.solve(base).real, True
        x, ok, _ = newton(builder, base, devices, prev, max_iter=60)
        return x, ok

    def advance(sol, h):
        for c in netlist.components:
            if hasattr(c, "advance_transient"):
                c.advance_transient(sol, builder.node_map, h)

    for i, t in enumerate(times):
        snap = _snapshot(netlist) if devices and i > 0 else None
        sol, ok = solve_step(t, dt, prev_sol)
        h_last = dt
        if not ok and snap is not None:
            # Retry the step as a run of shorter sub-steps.
            done = False
            for parts in (4, 16, 64):
                _restore(snap)
                h = dt / parts
                x = prev_sol
                good = True
                for k in range(1, parts + 1):
                    x, ok_k = solve_step(t - dt + k * h, h, x)
                    good = good and ok_k
                    if k < parts:
                        advance(x, h)
                if good:
                    sol, ok, h_last, done = x, True, h, True
                    stats["substeps"] += 1
                    break
            if not done:
                _restore(snap)
                sol, ok = solve_step(t, dt, prev_sol)
                h_last = dt
        if not ok:
            stats["nonconverged_steps"] += 1
        advance(sol, h_last)

        for name, idx in builder.node_map.items():
            waveforms[name][i] = sol[idx].real
        prev_sol = sol
        if progress is not None and (i % max(1, len(times) // 100) == 0):
            progress(i / len(times), t)

    if info is not None:
        info.update(stats)
    return times, waveforms
