"""Semiconductor devices: diode, BJT, MOSFET, JFET.

Each device is nonlinear. During Newton-Raphson the analysis calls
stamp_nonlinear(ctx, x), which evaluates the device at the present guess x
and stamps its linearised companion: the Jacobian of the terminal currents
(as conductances and transconductances) plus a constant current. Junction
voltages are limited between iterations with the SPICE3 rules (pnjlim for
p-n junctions, fetlim/limvds for FETs) so the iteration cannot overshoot
into exp() overflow.

The small-signal Jacobian from the last evaluation is kept, so AC analysis
linearises each device about the DC operating point.

Models: Shockley diode with reverse breakdown (BV) and a constant junction
capacitance (CJO); transport-form Ebers-Moll BJT with Early effect (VAF);
SPICE level-1 MOSFET; Shichman-Hodges JFET with channel-length modulation
(LAMBDA) and gate junctions. The limiting functions follow the published
SPICE3 algorithms (also used by CircuitJS1); the code here is our own.
"""

from dataclasses import dataclass
import math

from circuitforge.core.component import Component, Pin, ComponentType


VT_DEFAULT = 0.02585    # kT/q at ~300K
GMIN = 1e-12            # conductance across every junction, as in SPICE
_EXP_MAX = 80.0         # beyond this exp() is extended linearly


# ---------------------------------------------------------------------------
# Limiting (SPICE3 algorithms)
# ---------------------------------------------------------------------------
def pnjlim(vnew, vold, vt, vcrit):
    """Limit a p-n junction voltage step. Returns (v, limited)."""
    if vnew > vcrit and abs(vnew - vold) > 2 * vt:
        if vold > 0:
            arg = 1 + (vnew - vold) / vt
            vnew = vold + vt * math.log(arg) if arg > 0 else vcrit
        else:
            vnew = vt * math.log(vnew / vt)
        return vnew, True
    return vnew, False


def fetlim(vnew, vold, vto):
    """Limit a FET gate-source voltage step (SPICE3 DEVfetlim)."""
    vtsthi = abs(2 * (vold - vto)) + 2
    vtstlo = vtsthi / 2 + 2
    vtox = vto + 3.5
    delv = vnew - vold
    if vold >= vto:
        if vold >= vtox:
            if delv <= 0:
                if vnew >= vtox:
                    if -delv > vtstlo:
                        vnew = vold - vtstlo
                else:
                    vnew = max(vnew, vto + 2)
            elif delv >= vtsthi:
                vnew = vold + vtsthi
        else:
            if delv <= 0:
                vnew = max(vnew, vto - 0.5)
            else:
                vnew = min(vnew, vto + 4)
    else:
        if delv <= 0:
            if -delv > vtsthi:
                vnew = vold - vtsthi
        else:
            vtemp = vto + 0.5
            if vnew <= vtemp:
                if delv > vtstlo:
                    vnew = vold + vtstlo
            else:
                vnew = vtemp
    return vnew


def limvds(vnew, vold):
    """Limit a FET drain-source voltage step (SPICE3 DEVlimvds)."""
    if vold >= 3.5:
        if vnew > vold:
            vnew = min(vnew, 3 * vold + 2)
        elif vnew < 3.5:
            vnew = max(vnew, 2)
    else:
        if vnew > vold:
            vnew = min(vnew, 4)
        else:
            vnew = max(vnew, -0.5)
    return vnew


def _exp(a):
    """exp(a) and its derivative, extended linearly above _EXP_MAX."""
    if a > _EXP_MAX:
        e = math.exp(_EXP_MAX)
        return e * (1 + a - _EXP_MAX), e
    e = math.exp(a)
    return e, e


def _v(x, i):
    return 0.0 if i is None else float(x[i].real)


def _stamp_jacobian(ctx, nodes, J, ieq):
    """Stamp terminal currents i_k = sum_j J[k][j] * V_j + ieq[k], where
    i_k is the current flowing from node k into the device."""
    G, I = ctx.G, ctx.I
    for r, nr in enumerate(nodes):
        if nr is None:
            continue
        row = J[r]
        for c, nc in enumerate(nodes):
            if nc is not None and row[c] != 0.0:
                G[nr, nc] += row[c]
        I[nr] -= ieq[r]


def _stamp_small_signal(ctx, nodes, J):
    G = ctx.G
    for r, nr in enumerate(nodes):
        if nr is None:
            continue
        for c, nc in enumerate(nodes):
            if nc is not None and J[r][c] != 0.0:
                G[nr, nc] += J[r][c]


class _NonlinearMixin:
    """Shared plumbing: limiting state, small-signal storage, gmin stamps."""
    is_nonlinear = True

    def reset_limits(self):
        self._lim = {}
        self._limited = False
        self._ss = None

    def _limit_state(self):
        if not hasattr(self, "_lim") or self._lim is None:
            self._lim = {}
        return self._lim

    def _gmin_stamp(self, ctx, pairs):
        for a, b in pairs:
            ctx.stamp_conductance(ctx.node(self.pins[a].net), ctx.node(self.pins[b].net), GMIN)

    def stamp_ac(self, ctx, omega):
        nodes = [ctx.node(p.net) for p in self.pins[:self._n_terms]]
        ss = getattr(self, "_ss", None)
        if ss is not None:
            _stamp_small_signal(ctx, nodes, ss)
        else:
            self.stamp(ctx)
        self._stamp_capacitance_ac(ctx, omega)

    def _stamp_capacitance_ac(self, ctx, omega):
        pass

    def stamp_transient(self, ctx, dt, prev):
        # Linear part only; the transient analysis adds stamp_nonlinear().
        self._stamp_capacitance_tran(ctx, dt)

    def _stamp_capacitance_tran(self, ctx, dt):
        pass


@dataclass
class Diode(_NonlinearMixin, Component):
    """Shockley diode, I = Is * (exp(V/(n*Vt)) - 1), with optional reverse
    breakdown at BV (a Zener when BV > 0) and junction capacitance Cj0."""
    component_type: ComponentType = ComponentType.SEMICONDUCTOR
    is_nonlinear: bool = True
    Is: float = 1e-14    # saturation current
    n: float = 1.0       # ideality factor
    Vt: float = VT_DEFAULT
    Rs: float = 0.0      # series resistance (not modelled; kept for netlists)
    BV: float = 0.0      # reverse breakdown voltage, 0 = none
    IBV: float = 1e-3    # current at V = -BV (SPICE convention)
    Cj0: float = 0.0     # junction capacitance (F), taken as constant
    _n_terms = 2

    def pin_definitions(self):
        return [Pin(name="A", number=1), Pin(name="K", number=2)]

    def stamp(self, ctx):
        # Linear stand-in (open circuit) for callers that skip Newton.
        self._gmin_stamp(ctx, [(0, 1)])

    def _iv(self, v):
        nvt = self.n * self.Vt
        e, de = _exp(v / nvt)
        i = self.Is * (e - 1.0)
        g = self.Is * de / nvt
        if self.BV > 0:
            ibv = self.IBV if self.IBV > 0 else self.Is
            eb, deb = _exp(-(v + self.BV) / nvt)
            i -= ibv * eb
            g += ibv * deb / nvt
        return i + GMIN * v, g + GMIN

    def stamp_nonlinear(self, ctx, x):
        a = ctx.node(self.pins[0].net); k = ctx.node(self.pins[1].net)
        v = _v(x, a) - _v(x, k)
        lim = self._limit_state()
        nvt = self.n * self.Vt
        vcrit = nvt * math.log(nvt / (math.sqrt(2) * self.Is))
        vold = lim.get("v", 0.0)
        limited = False
        if self.BV > 0 and v < -self.BV / 2 and vold < -self.BV / 2 + 1:
            # breakdown side: limit the mirrored junction voltage
            vr, limited = pnjlim(-(v + self.BV), -(vold + self.BV), nvt, vcrit)
            v = -(vr + self.BV)
        else:
            v, limited = pnjlim(v, vold, nvt, vcrit)
        lim["v"] = v
        self._limited = limited
        i, g = self._iv(v)
        J = [[g, -g], [-g, g]]
        ieq = [i - g * v, -(i - g * v)]
        _stamp_jacobian(ctx, [a, k], J, ieq)
        self._ss = J
        self._op_current = i

    def _stamp_capacitance_ac(self, ctx, omega):
        if self.Cj0 > 0:
            ctx.stamp_conductance(ctx.node(self.pins[0].net), ctx.node(self.pins[1].net),
                                  1j * omega * self.Cj0)

    def init_transient(self, dt, initial):
        self._vc_prev = 0.0
        if initial:
            self._vc_prev = initial.get(self.pins[0].net, 0.0) - initial.get(self.pins[1].net, 0.0)

    def _stamp_capacitance_tran(self, ctx, dt):
        if self.Cj0 > 0 and dt > 0:
            a = ctx.node(self.pins[0].net); k = ctx.node(self.pins[1].net)
            g = self.Cj0 / dt
            ctx.stamp_conductance(a, k, g)
            ctx.stamp_current(k, a, g * getattr(self, "_vc_prev", 0.0))

    def advance_transient(self, sol, node_map, dt):
        a = node_map.get(self.pins[0].net); k = node_map.get(self.pins[1].net)
        self._vc_prev = _v(sol, a) - _v(sol, k)


@dataclass
class BJT(_NonlinearMixin, Component):
    """Bipolar transistor, transport-form Ebers-Moll with Early effect.
    Pins C, B, E. type_ is "NPN" or "PNP"."""
    component_type: ComponentType = ComponentType.SEMICONDUCTOR
    is_nonlinear: bool = True
    Is: float = 1e-15
    Bf: float = 100.0     # forward beta
    Br: float = 1.0       # reverse beta
    Vt: float = VT_DEFAULT
    Va: float = 0.0       # forward Early voltage (VAF), 0 = none
    type_: str = "NPN"
    _n_terms = 3

    def pin_definitions(self):
        return [Pin(name="C", number=1), Pin(name="B", number=2), Pin(name="E", number=3)]

    def stamp(self, ctx):
        self._gmin_stamp(ctx, [(1, 0), (1, 2)])

    def _sign(self):
        return -1.0 if str(self.type_).upper().startswith("P") else 1.0

    def evaluate(self, vbe, vbc):
        """Collector and base currents and their partial derivatives with
        respect to vbe and vbc, in NPN orientation."""
        vt = self.Vt
        ef, def_ = _exp(vbe / vt)
        er, der = _exp(vbc / vt)
        iF = self.Is * (ef - 1.0); gF = self.Is * def_ / vt
        iR = self.Is * (er - 1.0); gR = self.Is * der / vt
        if self.Va > 0:
            q = 1.0 + (vbe - vbc) / self.Va      # 1 + Vce/VAF
            if q < 0.05:
                q, dq = 0.05, 0.0
            else:
                dq = 1.0 / self.Va
        else:
            q, dq = 1.0, 0.0
        it = (iF - iR) * q
        ic = it - iR / self.Br
        ib = iF / self.Bf + iR / self.Br
        dic_dbe = gF * q + (iF - iR) * dq
        dic_dbc = -gR * q - (iF - iR) * dq - gR / self.Br
        dib_dbe = gF / self.Bf
        dib_dbc = gR / self.Br
        # gmin across both junctions
        ib += GMIN * (vbe + vbc); dib_dbe += GMIN; dib_dbc += GMIN
        ic -= GMIN * vbc; dic_dbc -= GMIN
        return ic, ib, dic_dbe, dic_dbc, dib_dbe, dib_dbc

    def stamp_nonlinear(self, ctx, x):
        s = self._sign()
        c = ctx.node(self.pins[0].net); b = ctx.node(self.pins[1].net); e = ctx.node(self.pins[2].net)
        vb, vc, ve = _v(x, b), _v(x, c), _v(x, e)
        vbe = s * (vb - ve); vbc = s * (vb - vc)
        lim = self._limit_state()
        vt = self.Vt
        vcrit = vt * math.log(vt / (math.sqrt(2) * self.Is))
        vbe, l1 = pnjlim(vbe, lim.get("vbe", 0.0), vt, vcrit)
        vbc, l2 = pnjlim(vbc, lim.get("vbc", 0.0), vt, vcrit)
        lim["vbe"], lim["vbc"] = vbe, vbc
        self._limited = l1 or l2
        ic, ib, gcbe, gcbc, gbbe, gbbc = self.evaluate(vbe, vbc)
        # Terminal currents into the device: Ic = s*ic, Ib = s*ib, Ie = -(Ic+Ib).
        # With vbe = s(Vb-Ve), vbc = s(Vb-Vc) the signs cancel in the Jacobian.
        Jc = [-gcbc, gcbe + gcbc, -gcbe]          # d Ic / d(Vc, Vb, Ve)
        Jb = [-gbbc, gbbe + gbbc, -gbbe]
        Je = [-(Jc[i] + Jb[i]) for i in range(3)]
        J = [Jc, Jb, Je]
        ic_eq = s * (ic - gcbe * vbe - gcbc * vbc)
        ib_eq = s * (ib - gbbe * vbe - gbbc * vbc)
        ieq = [ic_eq, ib_eq, -(ic_eq + ib_eq)]
        _stamp_jacobian(ctx, [c, b, e], J, ieq)
        self._ss = J
        self._op = {"ic": s * ic, "ib": s * ib, "vbe": vbe, "vbc": vbc}


def _fet_channel(sq, vgs, vds, vth, beta, lam):
    """Square-law channel current and derivatives for vds >= 0.
    sq=False: SPICE level 1 (MOSFET, beta = Kp*W/L, factor 1/2).
    sq=True: Shichman-Hodges JFET (beta*vds*(2*vgst - vds))."""
    vgst = vgs - vth
    if vgst <= 0:
        return 0.0, 0.0, 0.0
    k = beta if sq else 0.5 * beta
    m = 1.0 + lam * vds
    if vds < vgst:
        base = k * vds * (2 * vgst - vds)
        i = base * m
        gm = 2 * k * vds * m
        gds = 2 * k * (vgst - vds) * m + base * lam
    else:
        base = k * vgst * vgst
        i = base * m
        gm = 2 * k * vgst * m
        gds = base * lam
    return i, gm, gds


class _FETMixin(_NonlinearMixin):
    def _fet_stamp(self, ctx, x, vth, beta, lam, sq, sign):
        d = ctx.node(self.pins[0].net); g = ctx.node(self.pins[1].net); s = ctx.node(self.pins[2].net)
        vd, vg, vs = _v(x, d), _v(x, g), _v(x, s)
        vgs = sign * (vg - vs); vds = sign * (vd - vs)
        lim = self._limit_state()
        vgs_old, vds_old = lim.get("vgs", 0.0), lim.get("vds", 0.0)
        vgd_old = vgs_old - vds_old
        limited = False
        if vds_old >= 0:
            nv = fetlim(vgs, vgs_old, vth)
            limited |= nv != vgs
            vgs = nv
            nv = limvds(vds, vds_old)
            limited |= nv != vds
            vds = nv
        else:
            vgd = vgs - vds
            nv = fetlim(vgd, vgd_old, vth)
            limited |= nv != vgd
            vgd = nv
            nv = -limvds(-vds, -vds_old)
            limited |= nv != vds
            vds = nv
            vgs = vgd + vds
        lim["vgs"], lim["vds"] = vgs, vds
        self._limited = limited
        if vds >= 0:
            i, gm, gds = _fet_channel(sq, vgs, vds, vth, beta, lam)
            dId = [gds, gm, -(gm + gds)]               # d/d(vd, vg, vs)
        else:
            i2, gm, gds = _fet_channel(sq, vgs - vds, -vds, vth, beta, lam)
            i = -i2
            dId = [gm + gds, -gm, -gds]
        i += GMIN * vds
        dId[0] += GMIN; dId[2] -= GMIN
        # Drain current into the device = sign*i; Jacobian signs cancel.
        Jd = list(dId)
        Js = [-v for v in dId]
        Jg = [0.0, 0.0, 0.0]
        # Express the constant term in the sign-normalised voltages:
        # i(v) ~ i0 + dId[0]*(vd'-vd0') + dId[1]*(vg'-vg0') + dId[2]*(vs'-vs0'),
        # and only differences matter, so use vds and vgs (vs' = 0 frame).
        ic = i - dId[0] * vds - dId[1] * vgs
        id_eq = sign * ic
        J = [Jd, Jg, Js]
        ieq = [id_eq, 0.0, -id_eq]
        return [d, g, s], J, ieq, sign * i


@dataclass
class MOSFET(_FETMixin, Component):
    """SPICE level-1 MOSFET. Pins D, G, S, B (bulk tied to source in the
    model). type_ is "NMOS" or "PMOS"; Vth is given as for NMOS (a PMOS
    model's negative VTO is accepted and its magnitude used)."""
    component_type: ComponentType = ComponentType.SEMICONDUCTOR
    is_nonlinear: bool = True
    Kp: float = 20e-6      # process transconductance
    W: float = 1e-6
    L: float = 1e-6
    Vth: float = 0.7
    lambda_: float = 0.0
    type_: str = "NMOS"    # NMOS / PMOS
    _n_terms = 3

    def pin_definitions(self):
        return [Pin(name="D", number=1), Pin(name="G", number=2),
                Pin(name="S", number=3), Pin(name="B", number=4)]

    def stamp(self, ctx):
        self._gmin_stamp(ctx, [(0, 2)])

    def stamp_nonlinear(self, ctx, x):
        sign = -1.0 if str(self.type_).upper().startswith("P") else 1.0
        vth = abs(self.Vth) if sign < 0 else self.Vth
        beta = self.Kp * self.W / self.L
        nodes, J, ieq, idrain = self._fet_stamp(ctx, x, vth, beta, self.lambda_, False, sign)
        _stamp_jacobian(ctx, nodes, J, ieq)
        self._ss = J
        self._op = {"id": idrain}


@dataclass
class JFET(_FETMixin, Component):
    """Shichman-Hodges JFET with channel-length modulation and gate
    junction diodes. Pins D, G, S. type_ "NJF" or "PJF"."""
    component_type: ComponentType = ComponentType.SEMICONDUCTOR
    is_nonlinear: bool = True
    Beta: float = 1e-3
    Vto: float = -2.0
    lambda_: float = 0.0
    Is: float = 1e-14      # gate junction saturation current
    type_: str = "NJF"
    _n_terms = 3

    def pin_definitions(self):
        return [Pin(name="D", number=1), Pin(name="G", number=2), Pin(name="S", number=3)]

    def stamp(self, ctx):
        self._gmin_stamp(ctx, [(0, 2), (1, 2), (1, 0)])

    def stamp_nonlinear(self, ctx, x):
        sign = -1.0 if str(self.type_).upper().startswith("P") else 1.0
        # For a P-channel model SPICE gives VTO positive; mirror it.
        vto = -abs(self.Vto) if sign < 0 else self.Vto
        nodes, J, ieq, idrain = self._fet_stamp(ctx, x, vto, self.Beta, self.lambda_, True, sign)
        # gate-source and gate-drain junctions (anode at the gate for N)
        lim = self._limit_state()
        vt = VT_DEFAULT
        vcrit = vt * math.log(vt / (math.sqrt(2) * self.Is))
        d, g, s = nodes
        for key, other, col in (("vgsj", s, 2), ("vgdj", d, 0)):
            vj = sign * (_v(x, g) - _v(x, other))
            vj, l = pnjlim(vj, lim.get(key, 0.0), vt, vcrit)
            lim[key] = vj
            self._limited = self._limited or l
            e, de = _exp(vj / vt)
            ij = self.Is * (e - 1.0); gj = self.Is * de / vt
            # current gate -> other terminal
            J[1][1] += gj; J[1][col] -= gj
            J[col][1] -= gj; J[col][col] += gj
            ieq_j = sign * (ij - gj * vj)
            ieq[1] += ieq_j
            ieq[col] -= ieq_j
        _stamp_jacobian(ctx, nodes, J, ieq)
        self._ss = J
        self._op = {"id": idrain}
