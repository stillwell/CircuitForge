"""SPICE deck parser (circuitforge.simulation.spice)."""

import os

import pytest

from circuitforge.simulation.spice import parse_spice, SpiceParseError


def comp(nl, ref):
    c = nl.get(ref)
    assert c is not None, f"{ref} missing; have {[x.ref for x in nl.components]}"
    return c


def nets(c):
    return [p.net for p in c.pins]


# ---- AC / DC on sources (review finding 3) -------------------------------

@pytest.mark.parametrize("line, dc, mag, phase", [
    ("V1 in 0 AC 1", 0.0, 1.0, 0.0),
    ("V1 in 0 DC 0 AC 1", 0.0, 1.0, 0.0),
    ("V1 in 0 dc 2.5 ac 0.5 45", 2.5, 0.5, 45.0),
    ("V1 in 0 5 AC 1 -90", 5.0, 1.0, -90.0),
    ("V1 in 0 AC 2 DC 3", 3.0, 2.0, 0.0),
    ("V1 in 0 AC", 0.0, 1.0, 0.0),
    ("V1 in 0 DC=1.5 AC=2", 1.5, 2.0, 0.0),
])
def test_voltage_source_ac_and_dc(line, dc, mag, phase):
    nl, _ = parse_spice(f"t\n{line}\nR1 in 0 1k\n.end\n")
    v = comp(nl, "V1")
    assert v.ac_magnitude == pytest.approx(mag)
    assert v.ac_phase == pytest.approx(phase)
    assert float(v.value) == pytest.approx(dc)
    assert v.dc_value == pytest.approx(dc)
    assert nl.warnings == []


def test_ac_on_sin_source_and_current_source():
    nl, _ = parse_spice("t\nV1 a 0 DC 1 SIN(0 1 1k) AC 1 90\n"
                        "I1 0 b AC 2 30\nR1 a b 1k\n.end\n")
    v = comp(nl, "V1")
    assert type(v).__name__ == "SinSource"
    assert v.freq == pytest.approx(1e3)
    assert v.ac_magnitude == 1.0 and v.ac_phase == 90.0
    assert v.dc_value == 1.0
    i = comp(nl, "I1")
    assert type(i).__name__ == "CurrentSource"
    assert i.ac_magnitude == 2.0 and i.ac_phase == 30.0
    assert nl.warnings == []


def test_rc_ac_deck_is_not_all_zero():
    """End-to-end: the deck from the review used to give 0 V everywhere."""
    from circuitforge.simulation import Simulator
    nl, _ = parse_spice("RC\nV1 in 0 AC 1\nR1 in out 1k\nC1 out 0 100N\n.end\n")
    assert comp(nl, "C1").value == pytest.approx(1e-7)
    r = Simulator(nl).ac(10, 100e3, 10)
    out = [abs(complex(x)) for x in r.waveforms["out"]]
    assert out[0] == pytest.approx(1.0, abs=0.02)        # far below fc = 1.59 kHz
    assert out[-1] < 0.05                                 # far above fc


def test_pulse_pwl_exp_sources():
    nl, _ = parse_spice("t\nV1 a 0 PULSE(0 5 1u 1n 1n 10u 20u)\n"
                        "V2 b 0 PWL(0 0 1m 1 2m 0)\nV3 c 0 EXP(0 1 0 1u 5u 1u)\n"
                        "V4 d 0 pulse (0 1 0 1n 1n 1u 2u)\n.end\n")
    assert comp(nl, "V1").v2 == 5.0 and comp(nl, "V1").period == pytest.approx(20e-6)
    assert comp(nl, "V2").points[1] == (pytest.approx(1e-3), 1.0)
    assert comp(nl, "V3").tau1 == pytest.approx(1e-6)
    assert comp(nl, "V4").pw == pytest.approx(1e-6)
    assert nets(comp(nl, "V4")) == ["d", "0"]


# ---- syntax tolerance ---------------------------------------------------

def test_inline_comments_continuations_case():
    deck = ("Title line\n"
            "* full comment\n"
            "r1 IN out 1K ; trailing comment\n"
            "C1 out 0 $ capacitor value follows on next line\n"
            "+ 10N\n"
            "v1 IN 0 dc 1\n"
            ".TRAN 1U 1M\n"
            ".END\n"
            "R99 x y 1\n")
    nl, directives = parse_spice(deck)
    assert nl.name == "Title line"
    assert comp(nl, "r1").value == 1000.0
    assert comp(nl, "C1").value == pytest.approx(1e-8)
    assert nl.get("R99") is None                 # after .end
    assert ".TRAN 1U 1M" in directives
    assert nl.warnings == []


def test_capacitor_and_inductor_initial_conditions():
    nl, _ = parse_spice("t\nC1 a 0 1u IC=2.5\nL1 a b 1m IC = 0.1\nR1 b 0 1\n.end\n")
    assert comp(nl, "C1").initial_voltage == 2.5
    assert comp(nl, "L1").initial_current == pytest.approx(0.1)


def test_params_and_expressions():
    nl, _ = parse_spice("t\n.param rbase=1k gain=2\n"
                        "R1 a 0 {rbase*gain}\nR2 a b {rbase/4 + 50}\n"
                        "C1 b 0 {1u*2}\n.end\n")
    assert comp(nl, "R1").value == pytest.approx(2000)
    assert comp(nl, "R2").value == pytest.approx(300)
    assert comp(nl, "C1").value == pytest.approx(2e-6)


def test_expression_evaluator_is_not_eval():
    nl, _ = parse_spice("t\nR1 a 0 {__import__('os').getcwd()}\n"
                        "R2 a 0 {(1).__class__}\nR3 a 0 1k\n.end\n")
    assert nl.get("R1") is None and nl.get("R2") is None
    assert comp(nl, "R3").value == 1000.0
    assert len(nl.warnings) == 2


# ---- .model ---------------------------------------------------------------

def test_model_params_applied_to_devices():
    deck = """models
D1 a 0 DMOD
Q1 c b e QP
M1 d g 0 0 NM W=10u L=0.5u
J1 d g s JX
.model DMOD D(IS=2e-12 N=1.8 RS=0.5 BV=50 CJO=2p)
.model QP pnp (BF=150 BR=2 VAF=80 IS=1f)
.model NM NMOS (KP=50u VTO=0.6 LAMBDA=0.01 LEVEL=1)
.model JX NJF BETA=2m VTO=-1.5 LAMBDA=0.02
.end
"""
    nl, directives = parse_spice(deck)
    d = comp(nl, "D1")
    assert d.Is == pytest.approx(2e-12) and d.n == pytest.approx(1.8) and d.Rs == 0.5
    for attr, val in (("BV", 50.0), ("Cj0", 2e-12)):
        if hasattr(d, attr):
            assert getattr(d, attr) == pytest.approx(val)
    assert d.params["CJO"] == pytest.approx(2e-12)
    q = comp(nl, "Q1")
    assert q.type_ == "PNP" and q.Bf == 150 and q.Br == 2 and q.Is == pytest.approx(1e-15)
    if hasattr(q, "Va"):
        assert q.Va == 80
    m = comp(nl, "M1")
    assert m.type_ == "NMOS" and m.Kp == pytest.approx(50e-6) and m.Vth == 0.6
    assert m.lambda_ == 0.01 and m.W == pytest.approx(10e-6) and m.L == pytest.approx(0.5e-6)
    j = comp(nl, "J1")
    assert j.Beta == pytest.approx(2e-3) and j.Vto == -1.5
    if hasattr(j, "lambda_"):
        assert j.lambda_ == pytest.approx(0.02)
    assert any(x.lower().startswith(".model dmod") for x in directives)


def test_missing_or_mismatched_model_warns():
    nl, _ = parse_spice("t\nD1 a 0 NOPE\nQ1 c b e DM\n.model DM D(IS=1e-14)\n.end\n")
    assert comp(nl, "D1") and comp(nl, "Q1")
    text = " ".join(nl.warnings)
    assert "NOPE" in text and "DM" in text


def test_unknown_model_params_are_reported_once():
    nl, _ = parse_spice("t\nD1 a 0 DX\nD2 b 0 DX\n.model DX D(IS=1e-14 TT=5n XTI=3)\n.end\n")
    hits = [w for w in nl.warnings if "TT" in w]
    assert len(hits) == 1 and "XTI" in hits[0]


# ---- controlled sources ----------------------------------------------------

def test_h_and_f_sources():
    nl, _ = parse_spice("t\nV1 a 0 1\nVs a b 0\nR1 b 0 1k\n"
                        "H1 h 0 Vs 2k\nF1 f 0 Vs 3\nRh h 0 1\nRf f 0 1\n.end\n")
    h, f = comp(nl, "H1"), comp(nl, "F1")
    assert type(h).__name__ == "CCVS" and type(f).__name__ == "CCCS"
    assert h.r_m == 2000.0 and h.sense_source == "Vs" and nets(h) == ["h", "0"]
    assert f.beta == 3.0 and f.sense_source == "Vs" and nets(f) == ["f", "0"]
    assert nl.warnings == []


def test_poly_sources_are_reported():
    nl, directives = parse_spice("t\nE1 o 0 POLY(1) a 0 0 1\nG1 o 0 VALUE={V(a)*2}\n.end\n")
    assert nl.get("E1") is None and nl.get("G1") is None
    assert len(nl.warnings) == 2
    assert any(d.startswith("# unparsed: E1") for d in directives)


# ---- subcircuits ------------------------------------------------------------

DIVIDER = """sub test
V1 in 0 10
X1 in mid div
X2 mid out div RTOP=3k
.subckt div top bot PARAMS: RTOP=1k RBOT=1k
R1 top n1 {RTOP}
R2 n1 bot {RBOT}
X3 n1 0 load
.ends div
.subckt load a b
Rl a b 1meg
C1 a b 1n
.ends
.end
"""


def test_subckt_flattening_and_prefixes():
    nl, _ = parse_spice(DIVIDER)
    refs = sorted(c.ref for c in nl.components)
    assert refs == sorted(["V1", "X1.R1", "X1.R2", "X1.X3.Rl", "X1.X3.C1",
                           "X2.R1", "X2.R2", "X2.X3.Rl", "X2.X3.C1"])
    assert nets(comp(nl, "X1.R1")) == ["in", "X1.n1"]
    assert nets(comp(nl, "X1.R2")) == ["X1.n1", "mid"]
    assert nets(comp(nl, "X2.R2")) == ["X2.n1", "out"]
    assert nets(comp(nl, "X1.X3.Rl")) == ["X1.n1", "0"]      # ground stays global
    assert comp(nl, "X1.R1").value == 1000.0
    assert comp(nl, "X2.R1").value == 3000.0                  # instance param
    assert nl.warnings == []


def test_subckt_internal_h_source_and_global_nets():
    deck = ("t\n.global VDD\nX1 a sense\n.subckt sense p\nVs p q 0\nR1 q VDD 1\n"
            "F1 VDD 0 Vs 2\n.ends\nV1 a 0 1\nVdd VDD 0 5\n.end\n")
    nl, _ = parse_spice(deck)
    assert comp(nl, "X1.F1").sense_source == "X1.Vs"
    assert nets(comp(nl, "X1.R1")) == ["X1.q", "VDD"]


def test_subckt_errors_are_reported():
    deck = ("t\nX1 a b nosuch\nX2 a div\nX3 a b rec\n"
            ".subckt div p q\nR1 p q 1\n.ends\n"
            ".subckt rec p q\nX9 p q rec\n.ends\n.end\n")
    nl, directives = parse_spice(deck)
    text = " | ".join(nl.warnings)
    assert "nosuch" in text
    assert "2 ports" in text
    assert "recursive" in text
    assert sum(d.startswith("# unparsed") for d in directives) == 3


def test_subckt_expansion_is_capped():
    lines = ["bomb", "X0 a b s0"]
    for i in range(7):
        lines += [f".subckt s{i} p q"] + [f"X{k} p q s{i + 1}" for k in range(10)] + [".ends"]
    lines += [".subckt s7 p q", "R1 p q 1", ".ends", ".end"]
    with pytest.raises(SpiceParseError):
        parse_spice("\n".join(lines))


# ---- unsupported lines are visible --------------------------------------------

def test_unsupported_lines_are_listed_in_warnings():
    deck = ("t\nR1 a 0 1k\nB1 a 0 V=1\nS1 a 0 c 0 SW\nT1 a 0 b 0 Z0=50\n"
            ".noise V(a) V1 dec 10 1 1k\n.four 1k V(a)\n.control\nrun\n.endc\n.end\n")
    nl, directives = parse_spice(deck)
    assert [c.ref for c in nl.components] == ["R1"]
    text = " | ".join(nl.warnings)
    for needle in ("B1", "S1", "T1", ".noise", ".four", ".control"):
        assert needle in text
    assert "# unparsed: B1 a 0 V=1" in directives
    assert ".noise V(a) V1 dec 10 1 1k" in directives


def test_parse_errors_are_warnings_not_crashes():
    nl, directives = parse_spice("t\nR1 a 0 notanumber\nR2 a 0 1k\nC1 a\n.end\n")
    assert comp(nl, "R2")
    assert len(nl.warnings) == 2
    assert any(d.startswith("# parse_error") for d in directives)


# ---- .include --------------------------------------------------------------

def test_include_relative_to_base_dir(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "models.lib").write_text(
        "* models\n.model DX D(IS=3e-14)\n.include more.lib\n")
    (tmp_path / "lib" / "more.lib").write_text("R9 a 0 9k\n")
    nl, _ = parse_spice("t\n.include \"lib/models.lib\"\nD1 a 0 DX\n.end\n",
                        base_dir=str(tmp_path))
    assert comp(nl, "D1").Is == pytest.approx(3e-14)
    assert comp(nl, "R9").value == 9000.0
    assert nl.warnings == []


def test_include_refuses_escape_and_absolute(tmp_path):
    secret = tmp_path / "secret.lib"
    secret.write_text("R666 a 0 1\n")
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    deck = (f"t\n.include ../secret.lib\n.include {secret}\n.inc /etc/passwd\n"
            f".lib ../../../../etc/passwd\nR1 a 0 1\n.end\n")
    nl, _ = parse_spice(deck, base_dir=str(deck_dir))
    assert nl.get("R666") is None
    assert len([w for w in nl.warnings if "refused" in w]) == 4


def test_include_symlink_escape_refused(tmp_path):
    outside = tmp_path / "outside.lib"
    outside.write_text("R666 a 0 1\n")
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    try:
        os.symlink(outside, deck_dir / "link.lib")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    nl, _ = parse_spice("t\n.include link.lib\n.end\n", base_dir=str(deck_dir))
    assert nl.get("R666") is None
    assert any("refused" in w for w in nl.warnings)


def test_include_cycle_detected(tmp_path):
    (tmp_path / "a.lib").write_text("Ra a 0 1\n.include b.lib\n")
    (tmp_path / "b.lib").write_text("Rb b 0 1\n.include a.lib\n")
    nl, _ = parse_spice("t\n.include a.lib\n.end\n", base_dir=str(tmp_path))
    assert comp(nl, "Ra") and comp(nl, "Rb")
    assert any("cycle" in w for w in nl.warnings)


def test_self_include_detected(tmp_path):
    deck = tmp_path / "deck.cir"
    deck.write_text("t\n.include deck.cir\nR1 a 0 1\n.end\n")
    from circuitforge.io import read_spice_deck
    nl, _ = read_spice_deck(str(deck))
    # the deck itself is not tracked as an include root, so it is read once more
    # at most; never infinitely
    assert nl.get("R1") is not None


def test_include_without_base_dir_is_ignored_with_warning():
    nl, _ = parse_spice("t\n.include models.lib\nR1 a 0 1\n.end\n")
    assert comp(nl, "R1")
    assert any(".include" in w for w in nl.warnings)


def test_write_spice_round_trip_keeps_models():
    from circuitforge.simulation.spice import write_spice
    nl, _ = parse_spice("t\nR1 a 0 1k\nD1 a 0 DX\n.model DX D(IS=1e-15)\n.tran 1u 1m\n.end\n")
    text = write_spice(nl)
    nl2, _ = parse_spice(text)
    assert comp(nl2, "D1").Is == pytest.approx(1e-15)
    assert comp(nl2, "R1").value == 1000.0
