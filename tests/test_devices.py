"""Nonlinear devices and controlled sources in the Python engine.

Each check compares with a hand calculation or a textbook result, so a
regression shows up as a wrong number, not just a crash.
"""

import math

import numpy as np
import pytest

from circuitforge.simulation import (parse_spice, dc_operating_point, ac_analysis,
                                     transient_analysis)
from circuitforge.simulation.dc import dc_operating_point_info
from circuitforge.components.active import pnjlim, fetlim, limvds


def deck(text):
    nl, _ = parse_spice(text)
    return nl


def test_limiting_functions():
    # a large forward step is pulled back to a log step
    v, lim = pnjlim(5.0, 0.6, 0.02585, 0.6)
    assert lim and 0.6 < v < 0.8
    v, lim = pnjlim(0.3, 0.29, 0.02585, 0.6)
    assert not lim and v == 0.3
    assert fetlim(20.0, 0.0, 1.0) <= 1.5
    assert limvds(50.0, 1.0) == 4


def test_diode_forward_drop():
    nl = deck("""diode
V1 in 0 5
R1 in a 1k
D1 a 0 DMOD
.model DMOD D(IS=1e-14 N=1)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    vd = op["a"]
    i = (5 - vd) / 1000
    # Shockley: vd = n Vt ln(i/Is + 1)
    assert vd == pytest.approx(0.02585 * math.log(i / 1e-14 + 1), abs=2e-3)
    assert 0.6 < vd < 0.75


def test_zener_breakdown_regulates():
    nl = deck("""zener
V1 in 0 12
R1 in out 220
D1 0 out DZ
RL out 0 1k
.model DZ D(IS=1e-14 BV=5.6)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    assert 5.5 < op["out"] < 6.0


def test_npn_bias_point_and_beta():
    # Base driven through 100k from 5 V; Ic should be close to Bf * Ib.
    nl = deck("""npn
VCC vcc 0 10
VB vb 0 5
RB vb b 100k
RC vcc c 1k
Q1 c b 0 QN
.model QN NPN(IS=1e-15 BF=100)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    ib = (5 - op["b"]) / 100e3
    ic = (10 - op["c"]) / 1e3
    assert 0.6 < op["b"] < 0.8
    assert ic / ib == pytest.approx(100, rel=0.02)


def test_pnp_mirror_of_npn():
    nl = deck("""pnp
VEE vee 0 10
VB vb 0 5
RB b vb 100k
RC c 0 1k
Q1 c b vee QP
.model QP PNP(IS=1e-15 BF=100)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    ib = (op["b"] - 5) / 100e3
    ic = op["c"] / 1e3
    assert ic / ib == pytest.approx(100, rel=0.02)


def test_early_effect_raises_collector_current():
    base = """early
VCC vcc 0 10
IB 0 b 10u
Q1 vcc b 0 QN
.model QN NPN(IS=1e-15 BF=100 {extra})
.end
"""
    def ic(extra):
        nl = deck(base.format(extra=extra))
        dc_operating_point(nl)
        return nl.get("Q1")._op["ic"]
    i0, ia = ic(""), ic("VAF=50")
    assert i0 == pytest.approx(1e-3, rel=0.02)
    # Ic grows by about (1 + Vce/VAF) = 1 + 10/50
    assert ia / i0 == pytest.approx(1.2, rel=0.03)


@pytest.mark.parametrize("swap", [False, True])
def test_nmos_triode_and_saturation(swap):
    # beta = KP*W/L = 2e-3; Vgs = 5, Vth = 1
    d, s = ("0", "d") if swap else ("d", "0")
    nl = deck(f"""nmos
VDD vdd 0 10
VG g 0 5
RD vdd d 1k
M1 {d} g {s} {s} NM W=10u L=10u
.model NM NMOS(KP=2e-3 VTO=1)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    if not swap:
        vds = op["d"]
        idd = (10 - vds) / 1e3
        # triode: Id = beta*((Vgs-Vth)*Vds - Vds^2/2)
        assert idd == pytest.approx(2e-3 * (4 * vds - vds * vds / 2), rel=1e-3)
    else:
        # source and drain swapped on purpose: the source node "d" now
        # sits above ground, and the device still conducts symmetrically
        assert 0 < op["d"] < 10


def test_nmos_saturation_current():
    nl = deck("""sat
VDD d 0 10
VG g 0 3
M1 d g 0 0 NM
.model NM NMOS(KP=1e-3 VTO=1 LAMBDA=0)
.end
""")
    dc_operating_point(nl)
    # Id = KP/2 * W/L * (Vgs-Vth)^2 = 0.5e-3 * 4 = 2 mA
    assert nl.get("M1")._op["id"] == pytest.approx(2e-3, rel=1e-3)


def test_pmos_load():
    nl = deck("""pmos
VDD vdd 0 5
VG g 0 0
M1 d g vdd vdd PM
RL d 0 10k
.model PM PMOS(KP=1e-3 VTO=-1)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    assert op["d"] > 4.5   # switched fully on


def test_jfet_saturation_current():
    # Vgs = 0: Idss = BETA * VTO^2 = 1e-3 * 4 = 4 mA
    nl = deck("""jfet
VDD d 0 10
J1 d 0 0 JN
.model JN NJF(BETA=1e-3 VTO=-2)
.end
""")
    dc_operating_point(nl)
    assert nl.get("J1")._op["id"] == pytest.approx(4e-3, rel=1e-3)


def test_vcvs_with_nonlinear_devices():
    # Regression: auxiliary-current rows used to collide on the second
    # Newton iteration when a VCVS followed a voltage source.
    nl = deck("""vcvs
V1 in 0 1
E1 out 0 in 0 3
R1 out a 1k
D1 a 0 DM
.model DM D(IS=1e-14)
.end
""")
    op, info = dc_operating_point_info(nl)
    assert info["converged"]
    assert op["out"] == pytest.approx(3.0, abs=1e-6)
    assert 0.6 < op["a"] < 0.75


def test_ccvs_and_cccs():
    nl = deck("""controlled
V1 in 0 1
VS in a 0
R1 a 0 1k
H1 h 0 VS 2k
RH h 0 1k
F1 0 f VS 3
RF f 0 1k
.end
""")
    op = dc_operating_point(nl)
    # sense current 1 mA
    assert op["h"] == pytest.approx(2.0, abs=1e-9)
    # 3 mA from out+ (ground) through F1 into f: +3 V across 1k
    assert op["f"] == pytest.approx(3.0, abs=1e-9)


def test_ccvs_inside_subcircuit():
    nl = deck("""sub
.subckt amp in out
VS in x 0
RX x 0 1k
H1 out 0 VS 5k
.ends
V1 a 0 1
X1 a b amp
RL b 0 1k
.end
""")
    op = dc_operating_point(nl)
    assert op["b"] == pytest.approx(5.0, abs=1e-9)


def test_half_wave_rectifier_conducts_in_transient():
    nl = deck("""rect
V1 in 0 SIN(0 10 50)
D1 in out DM
R1 out 0 1k
.model DM D(IS=1e-14)
.end
""")
    info = {}
    t, wf = transient_analysis(nl, 0, 0.04, 2e-5, method="trap", info=info)
    out = wf["out"]
    assert info["nonconverged_steps"] == 0
    assert out.max() == pytest.approx(10 - 0.7, abs=0.15)
    assert out.min() > -0.01            # blocks the negative half


def test_source_has_no_one_step_lag():
    nl = deck("""step
V1 in 0 PWL(0 0 1m 1)
R1 in 0 1k
.end
""")
    t, wf = transient_analysis(nl, 0, 1e-3, 1e-4)
    assert wf["in"] == pytest.approx(t / 1e-3, abs=1e-9)


def test_common_emitter_ac_gain_uses_operating_point():
    nl = deck("""ce
VCC vcc 0 12
VIN in 0 DC 0 AC 1
C1 in b 10u
R1 vcc b 47k
R2 b 0 10k
RC vcc c 4.7k
RE e 0 1k
CE e 0 1m
Q1 c b e QN
.model QN NPN(IS=1e-15 BF=150)
.end
""")
    op = dc_operating_point(nl)
    ic = (12 - op["c"]) / 4.7e3
    freqs, res = ac_analysis(nl, [10e3])
    gain = abs(res["c"][0])
    # gm*RC with gm = Ic/Vt, reduced a little by the bias network
    expected = ic / 0.02585 * 4.7e3
    assert gain == pytest.approx(expected, rel=0.08)
    assert gain > 100
