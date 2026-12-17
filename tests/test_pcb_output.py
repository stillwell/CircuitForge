"""Gerber / drill output, autorouter, DRC, KiCad and S-expression I/O."""

import os
import re
import subprocess
import sys
import shutil

import pytest

from circuitforge.core.netlist import Netlist
from circuitforge.core.component import Component, Pin
from circuitforge.components import Resistor, Capacitor, VoltageSource
from circuitforge.pcb import Board, GridRouter, DRC
from circuitforge.pcb.pad import Pad, PadShape
from circuitforge.io import (write_gerber, write_gerber_set, write_excellon,
                             write_kicad_pcb, read_kicad_pcb)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def gerber(board, layer, tmp_path):
    p = tmp_path / f"{layer}.gbr"
    write_gerber(board, layer, str(p))
    return p.read_text()


def flashes(text, defs_text=None):
    """[(aperture definition, x_mm, y_mm)] for every D03 flash."""
    defs = dict(re.findall(r"%ADD(\d+)([^*]+)\*%", defs_text or text))
    cur, out = None, []
    for line in text.splitlines():
        m = re.fullmatch(r"D(\d+)\*", line)
        if m and int(m.group(1)) >= 10:
            cur = defs[m.group(1)]
            continue
        m = re.fullmatch(r"X(-?\d+)Y(-?\d+)D03\*", line)
        if m:
            out.append((cur, int(m.group(1)) / 1e6, int(m.group(2)) / 1e6))
    return out


def example_board():
    """Same board as examples/build_pcb.py."""
    nl = Netlist(name="example_board")
    nl.add(VoltageSource(ref="V1", dc_value=5.0,
                         pins=[Pin(name="+", number=1, net="VCC"),
                               Pin(name="-", number=2, net="0")]))
    nl.add(Capacitor(ref="C1", value=100e-9,
                     pins=[Pin(name="1", number=1, net="VCC"),
                           Pin(name="2", number=2, net="0")]))
    nl.add(Resistor(ref="R1", value=330,
                    pins=[Pin(name="1", number=1, net="VCC"),
                          Pin(name="2", number=2, net="LED")]))
    board = Board(width=40, height=30, copper_layers=2)
    board.netlist = nl
    board.place("V1", "DIP-4", x=5, y=10)
    board.place("C1", "C_0805", x=15, y=10)
    board.place("R1", "R_0805", x=25, y=10)
    return board


# ---- Gerber -----------------------------------------------------------------

def test_mask_and_paste_layers_have_pads(tmp_path):
    b = example_board()
    f_mask = flashes(gerber(b, "F.Mask", tmp_path))
    b_mask = flashes(gerber(b, "B.Mask", tmp_path))
    f_paste = flashes(gerber(b, "F.Paste", tmp_path))
    b_paste = flashes(gerber(b, "B.Paste", tmp_path))
    assert len(f_mask) == 4 + 2 + 2           # DIP-4 + two 0805s
    assert len(b_mask) == 4                   # through-hole pads only
    assert len(f_paste) == 4                  # SMD only
    assert b_paste == []
    # mask openings are expanded by solder_mask_margin (0.05 mm per side)
    rect = [d for d, x, y in f_mask if d.startswith("R,")]
    assert rect and all(d == "R,1.150000X1.250000" for d in rect)
    circ = [d for d, x, y in f_mask if d.startswith("C,")]
    assert circ and all(d == "C,1.700000" for d in circ)
    paste = {d for d, x, y in f_paste}
    assert paste == {"R,1.050000X1.150000"}


def test_rect_pads_use_real_width_and_height(tmp_path):
    b = Board(width=30, height=30)
    b.place("U1", "LQFP-32", x=15, y=15)
    defs = {d for d, x, y in flashes(gerber(b, "F.Cu", tmp_path))}
    # 1.5 x 0.3 pads on two sides, 0.3 x 1.5 on the other two; never 1.5 x 1.5
    assert defs == {"R,1.500000X0.300000", "R,0.300000X1.500000"}


def test_oval_pads_use_obround_apertures(tmp_path):
    b = Board(width=30, height=30)
    pl = b.place("J1", "TO-92", x=10, y=10)
    for pad in pl.footprint.pads:
        pad.width, pad.height = 1.2, 2.0
    defs = {d for d, x, y in flashes(gerber(b, "F.Cu", tmp_path))}
    assert defs == {"O,1.200000X2.000000"}
    b.placements[0].rotation = 90
    defs = {d for d, x, y in flashes(gerber(b, "F.Cu", tmp_path))}
    assert defs == {"O,2.000000X1.200000"}


def test_footprint_rotation_moves_pads(tmp_path):
    b = Board(width=30, height=30)
    b.place("R1", "R_0805", x=10, y=10, rotation=90)
    fl = flashes(gerber(b, "F.Cu", tmp_path))
    # 0805 pads at x = +-1.05 mm; rotated 90 deg they sit above/below the centre.
    # Gerber Y is up, board Y is down: board (10, 8.95) -> gerber (10, -8.95)
    got = sorted((round(x, 4), round(y, 4)) for d, x, y in fl)
    assert got == [(10.0, -11.05), (10.0, -8.95)]
    assert {d for d, x, y in fl} == {"R,1.150000X1.050000"}   # w/h swapped


def test_arbitrary_rotation_uses_macro(tmp_path):
    b = Board(width=30, height=30)
    b.place("Q1", "SOT-23", x=10, y=10, rotation=45)
    text = gerber(b, "F.Cu", tmp_path)
    assert re.search(r"%AMROTRECT\d+\*21,1,0\.6,0\.9,0,0,45\*%", text)


def test_bottom_side_footprint(tmp_path):
    b = Board(width=30, height=30)
    b.place("C1", "C_0805", x=10, y=10, side="bottom")
    assert flashes(gerber(b, "F.Cu", tmp_path)) == []
    assert flashes(gerber(b, "F.Mask", tmp_path)) == []
    assert len(flashes(gerber(b, "B.Cu", tmp_path))) == 2
    assert len(flashes(gerber(b, "B.Mask", tmp_path))) == 2
    assert len(flashes(gerber(b, "B.Paste", tmp_path))) == 2


def test_zone_is_a_region_with_other_nets_knocked_out(tmp_path):
    b = example_board()
    b.add_zone(net="0", layer="B.Cu", polygon=[(0, 0), (40, 0), (40, 30), (0, 30)])
    text = gerber(b, "B.Cu", tmp_path)
    assert "G36*" in text and "G37*" in text
    region = text[text.index("G36*"):text.index("G37*")]
    assert "X40000000Y-30000000D01*" in region
    clear = text[text.index("%LPC*%"):text.index("%LPD*%", text.index("%LPC*%"))]
    knocked = flashes(clear, text)
    # three of the DIP-4 pads are not on net 0; pad 2 ("-" of V1) is
    assert len(knocked) == 3
    assert (6.27, -6.19) not in {(round(x, 2), round(y, 2)) for d, x, y in knocked}
    # every pad is drawn again in dark polarity after the knock-outs
    assert len(flashes(text[text.index("%LPD*%", text.index("%LPC*%")):], text)) == 4


def test_gerber_set_files_and_attributes(tmp_path):
    b = example_board()
    paths = write_gerber_set(b, str(tmp_path / "g"))
    names = {os.path.basename(p) for p in paths}
    assert {"board-F_Cu.GTL", "board-B_Cu.GBL", "board-F_Mask.GTS",
            "board-F_Paste.GTP", "board-Edge_Cuts.GKO"} <= names
    gtl = (tmp_path / "g" / "board-F_Cu.GTL").read_text()
    assert "%TF.FileFunction,Copper,L1,Top*%" in gtl
    assert gtl.rstrip().endswith("M02*")


# ---- Excellon -------------------------------------------------------------

def test_drill_file_decimal_metric_and_rotation(tmp_path):
    b = Board(width=30, height=30)
    b.place("Q1", "TO-92", x=10, y=10, rotation=90)
    b.add_via(5, 5, net="X")
    path = tmp_path / "b.drl"
    write_excellon(b, str(path))
    text = path.read_text()
    assert "METRIC" in text and "FMAT,2" in text
    hits = re.findall(r"^X(-?[\d.]+)Y(-?[\d.]+)$", text, re.M)
    assert hits and all("." in x and "." in y for x, y in hits)
    pts = sorted((float(x), float(y)) for x, y in hits)
    # TO-92 pads at x = -1.27, 0, 1.27; rotated 90 they line up vertically
    assert pts == sorted([(10.0, -11.27), (10.0, -10.0), (10.0, -8.73), (5.0, -5.0)])
    assert re.search(r"^T1C0\.800$", text, re.M)


# ---- autorouter -------------------------------------------------------------

def test_router_routes_example_board_cleanly():
    b = example_board()
    rats = b.ratsnest()
    assert len(rats) == 2                    # V1+, C1.1 and R1.1 on VCC
    router = GridRouter(b)
    routed = router.route_netlist(rats)
    assert len(routed) == len(rats)
    assert router.failed == []
    assert DRC().run(b) == []
    # every trace starts and ends on copper of its net
    for t in routed:
        assert t.net == "VCC" and t.segments


def test_router_multi_net_two_layer_with_rotation():
    nl = Netlist("t")
    nl.add(Component(ref="U1", pins=[Pin(name=str(i), number=i, net=f"N{i}")
                                     for i in range(1, 9)]))
    for i in range(1, 9):
        nl.add(Resistor(ref=f"R{i}", value=1e3,
                        pins=[Pin(name="1", number=1, net=f"N{i}"),
                              Pin(name="2", number=2, net=f"M{i % 4}")]))
    b = Board(width=50, height=40)
    b.netlist = nl
    b.place("U1", "SOIC-8", 25, 20, rotation=90)
    for i in range(1, 9):
        b.place(f"R{i}", "R_0603", 8 + (i - 1) * 5, 6 if i <= 4 else 34,
                rotation=90 if i % 2 else 0, side="bottom" if i == 3 else "top")
    rats = b.ratsnest()
    router = GridRouter(b)
    routed = router.route_netlist(rats)
    assert router.failed == []
    assert len(routed) == len(rats) == 12
    assert b.vias                              # R3 is on the bottom
    assert DRC().run(b) == []


def test_router_reports_unroutable_net():
    nl = Netlist("t")
    nl.add(Resistor(ref="R1", value=1, pins=[Pin(name="1", number=1, net="A"),
                                             Pin(name="2", number=2, net="B")]))
    nl.add(Resistor(ref="R2", value=1, pins=[Pin(name="1", number=1, net="A"),
                                             Pin(name="2", number=2, net="C")]))
    b = Board(width=20, height=20)
    b.netlist = nl
    b.place("R1", "R_0805", 5, 10)
    b.place("R2", "R_0805", 15, 10)
    # wall of foreign copper across the board on both layers
    b.add_trace("WALL", [(10, 0.2, 10, 19.8)], layer="F.Cu", width=1.0)
    b.add_trace("WALL", [(10, 0.2, 10, 19.8)], layer="B.Cu", width=1.0)
    router = GridRouter(b)
    routed = router.route_netlist(b.ratsnest())
    assert routed == [] and router.failed == ["A"]


def test_example_script_routes_all_nets(tmp_path):
    work = tmp_path / "examples"
    shutil.copytree(os.path.join(ROOT, "examples"), work,
                    ignore=shutil.ignore_patterns("output"))
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, str(work / "build_pcb.py")], cwd=str(work),
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    m_rats = re.search(r"Ratsnest: (\d+) unrouted", r.stdout)
    m_routed = re.search(r"Routed (\d+) nets", r.stdout)
    assert m_rats and m_routed
    assert int(m_rats.group(1)) > 0
    assert m_routed.group(1) == m_rats.group(1)
    assert "DRC: 0 violations" in r.stdout
    gts = (work / "output" / "gerbers" / "board-F_Mask.GTS").read_text()
    assert "D03*" in gts


# ---- DRC ----------------------------------------------------------------

def _two_resistors(gap_mm, net2="B"):
    nl = Netlist("t")
    nl.add(Resistor(ref="R1", value=1, pins=[Pin(name="1", number=1, net="A"),
                                             Pin(name="2", number=2, net="A2")]))
    nl.add(Resistor(ref="R2", value=1, pins=[Pin(name="1", number=1, net=net2),
                                             Pin(name="2", number=2, net="B2")]))
    b = Board(width=30, height=30)
    b.netlist = nl
    # R_0805 pads are 1.05 wide at x = +-1.05: R1 pad "2" right edge at x0+1.575
    b.place("R1", "R_0805", 10, 10)
    b.place("R2", "R_0805", 10 + 3.15 + gap_mm, 10)
    return b


def clearance(violations):
    return [v for v in violations if v.rule.startswith("clearance")]


def test_drc_pad_to_pad_clearance():
    assert clearance(DRC().run(_two_resistors(0.5))) == []
    v = clearance(DRC().run(_two_resistors(0.05)))
    assert [x.rule for x in v] == ["clearance_pad-pad"]
    assert "R1.2" in v[0].message and "R2.1" in v[0].message
    # same net: no violation
    b = _two_resistors(0.05)
    b.netlist.get("R2").pins[0].net = "A2"
    b.netlist = _rebuild(b.netlist)
    assert clearance(DRC().run(b)) == []


def _rebuild(nl):
    new = Netlist(nl.name)
    for c in nl.components:
        new.add(c)
    return new


def test_drc_pad_to_trace_and_trace_widths():
    b = _two_resistors(1.0)
    # trace of net Z passing 0.05 mm below R1's pad 1 (x 8.425..9.475, y 9.425..10.575)
    y = 10.575 + 0.05 + 0.125
    b.add_trace("Z", [(5, y, 9, y)], layer="F.Cu", width=0.25)
    v = clearance(DRC().run(b))
    assert [x.rule for x in v] == ["clearance_pad-trace"]
    # crossing traces of different nets are a short, even with widths
    b2 = Board(width=30, height=30)
    b2.add_trace("P", [(5, 5, 15, 5)], width=0.25)
    b2.add_trace("Q", [(10, 0.5, 10, 9.5)], width=0.25)
    v2 = clearance(DRC().run(b2))
    assert [x.rule for x in v2] == ["clearance"] and "short" in v2[0].message


# ---- KiCad + S-expressions ------------------------------------------------

def test_kicad_pcb_round_trip_keeps_rotation_side_and_nets(tmp_path):
    b = example_board()
    b.place("Q1", "SOT-23", 30, 20, rotation=30, side="bottom")
    GridRouter(b).route_netlist(b.ratsnest())
    b.add_zone(net="0", layer="B.Cu", polygon=[(0, 0), (40, 0), (40, 30), (0, 30)])
    path = tmp_path / "b.kicad_pcb"
    write_kicad_pcb(b, path=str(path))
    b2 = read_kicad_pcb(str(path))
    assert [p.ref for p in b2.placements] == [p.ref for p in b.placements]
    for p1, p2 in zip(b.placements, b2.placements):
        assert p1.side == p2.side and p1.rotation == p2.rotation
        for a, c in zip(p1.footprint.pads, p2.footprint.pads):
            assert p1.pad_world(a) == pytest.approx(p2.pad_world(c))
            assert p1.pad_angle(a) == pytest.approx(p2.pad_angle(c))
            assert a.layer == c.layer
    nets2 = b2.net_pads()
    assert {pl.ref for pl, pad in nets2["VCC"]} == {"V1", "C1", "R1"}
    assert len(b2.zones) == 1 and b2.zones[0].net == "0"
    assert {t.net for t in b2.traces} == {"VCC"}
    assert DRC().run(b2) == []


def test_sexpr_keeps_utf8_and_handles_escapes():
    from circuitforge.io.sexpr import parse, dump
    tree = parse('(fp (value "10µF") (desc "100Ω \\"quoted\\" back\\\\slash") (n "\\n"))')
    assert tree[1] == ["value", "10µF"]
    assert tree[2] == ["desc", '100Ω "quoted" back\\slash']
    assert tree[3] == ["n", "\\n"]
    assert parse(dump(tree)) == tree


def test_sexpr_deep_nesting_does_not_recurse():
    from circuitforge.io.sexpr import parse, SExprError
    deep = "(" * 5000 + "x" + ")" * 5000
    node = parse(deep)
    depth = 0
    while isinstance(node, list):
        node = node[0]
        depth += 1
    assert depth == 5000 and node == "x"
    with pytest.raises(SExprError):
        parse("(" * 20000 + ")" * 20000)
    with pytest.raises(SExprError):
        parse("((a b)")
    with pytest.raises(SExprError):
        parse(")")
