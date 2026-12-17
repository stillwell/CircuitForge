"""Design Rule Check (DRC).

Checks:

* trace width
* copper clearance between different nets on the same layer, edge to
  edge (widths included): trace-trace, pad-pad, pad-trace, via-trace,
  via-pad and via-via
* drill sizes and via annular rings
* courtyard overlaps (rotation-aware bounding boxes)

Objects are compared when both nets are known and differ. When a net is
unknown (no netlist, no pad net) only pads of different footprints are
compared; unknown-net traces and vias are skipped, since they may well be
on the same net.
"""

from dataclasses import dataclass, field
from typing import List, Tuple, Optional

from .geometry import (Shape, shape_distance, pad_shape, segment_shape,
                       via_shape, rotate)


@dataclass
class DRCRule:
    min_trace_width: float = 0.15      # mm
    min_clearance: float = 0.15
    min_drill: float = 0.25
    min_via_annular_ring: float = 0.1
    min_silk_to_pad: float = 0.1
    min_hole_to_hole: float = 0.5
    board_edge_clearance: float = 0.3


@dataclass
class DRCViolation:
    severity: str        # 'error' | 'warning' | 'info'
    rule: str
    message: str
    location: Optional[Tuple[float, float]] = None


class DRC:
    """Run DRC against a Board."""

    def __init__(self, rules: DRCRule = None):
        self.rules = rules or DRCRule()
        self.violations: List[DRCViolation] = []

    def run(self, board):
        self.violations.clear()
        self._check_traces(board)
        self._check_pads(board)
        self._check_vias(board)
        self._check_clearance(board)
        self._check_courtyards(board)
        return self.violations

    def _check_traces(self, board):
        for trace in board.traces:
            for seg in trace.segments:
                if seg.width < self.rules.min_trace_width:
                    self.violations.append(DRCViolation(
                        severity="error", rule="min_trace_width",
                        message=f"trace {trace.net} segment width "
                                f"{seg.width}mm < {self.rules.min_trace_width}mm",
                        location=(seg.x1, seg.y1)))

    def _check_pads(self, board):
        for fpi in board.placements:
            for pad in fpi.footprint.pads:
                if pad.is_through_hole:
                    if pad.drill_diameter < self.rules.min_drill:
                        self.violations.append(DRCViolation(
                            severity="error", rule="min_drill",
                            message=f"pad {fpi.ref}.{pad.name} drill "
                                    f"{pad.drill_diameter}mm < min",
                            location=_pad_xy(fpi, pad)))

    def _check_vias(self, board):
        for v in board.vias:
            ring = (v.diameter - v.drill) / 2
            if ring < self.rules.min_via_annular_ring:
                self.violations.append(DRCViolation(
                    severity="error", rule="min_via_ring",
                    message=f"via annular ring {ring:.3f}mm < min",
                    location=(v.x, v.y)))
            if v.drill < self.rules.min_drill:
                self.violations.append(DRCViolation(
                    severity="error", rule="min_drill",
                    message=f"via drill {v.drill}mm < min",
                    location=(v.x, v.y)))

    # ---- copper clearance ----
    def _copper_shapes(self, board):
        cu = [l.name for l in board.layers if l.type_ == "copper"] or ["F.Cu", "B.Cu"]
        netmap = board.pad_net_map() if hasattr(board, "pad_net_map") else {}
        shapes = []
        for fpi in board.placements:
            for pad in fpi.footprint.pads:
                if hasattr(fpi, "pad_shape"):
                    base = fpi.pad_shape(pad)
                    layers = fpi.pad_copper_layers(pad, cu)
                else:
                    base = pad_shape(fpi.x + pad.x, fpi.y + pad.y, pad.width,
                                     pad.height, pad.shape, pad.rotation)
                    layers = cu if pad.is_through_hole else [pad.layer]
                net = pad.net or netmap.get((id(fpi), pad.name))
                for layer in layers:
                    shapes.append(Shape(base.pts, base.r, layer, net, "pad",
                                        f"{fpi.ref}.{pad.name}"))
        for t in board.traces:
            for s in t.segments:
                base = segment_shape(s)
                shapes.append(Shape(base.pts, base.r, s.layer, s.net or t.net or None,
                                    "trace", f"trace {s.net or t.net}"))
        for v in board.vias:
            base = via_shape(v)
            for layer in cu:
                shapes.append(Shape(base.pts, base.r, layer, v.net, "via",
                                    f"via {v.net}"))
        return shapes

    @staticmethod
    def _owner(shape):
        return shape.label.split(".", 1)[0] if shape.kind == "pad" else None

    def _check_clearance(self, board):
        shapes = self._copper_shapes(board)
        bucket = 5.0
        grid = {}
        for i, s in enumerate(shapes):
            x0, y0, x1, y1 = s.bbox()
            for gx in range(int(x0 // bucket), int(x1 // bucket) + 1):
                for gy in range(int(y0 // bucket), int(y1 // bucket) + 1):
                    grid.setdefault((s.layer, gx, gy), []).append(i)
        seen = set()
        reported = set()
        c = self.rules.min_clearance
        for idxs in grid.values():
            for a in range(len(idxs)):
                for b in range(a + 1, len(idxs)):
                    i, j = idxs[a], idxs[b]
                    key = (min(i, j), max(i, j))
                    if key in seen:
                        continue
                    seen.add(key)
                    s1, s2 = shapes[i], shapes[j]
                    if not self._different_nets(s1, s2):
                        continue
                    bb1, bb2 = s1.bbox(), s2.bbox()
                    if (bb1[2] + c < bb2[0] or bb2[2] + c < bb1[0] or
                            bb1[3] + c < bb2[1] or bb2[3] + c < bb1[1]):
                        continue
                    d = shape_distance(s1, s2)
                    if d < c - 1e-9:
                        pair = (s1.layer, s1.label, s2.label)
                        if pair in reported:
                            continue
                        reported.add(pair)
                        kinds = "-".join(sorted((s1.kind, s2.kind)))
                        rule = "clearance" if kinds == "trace-trace" else f"clearance_{kinds}"
                        what = "short" if d <= 0 else f"clearance {max(d, 0):.3f}mm"
                        self.violations.append(DRCViolation(
                            severity="error", rule=rule,
                            message=f"{what} between {s1.label} ({s1.net}) and "
                                    f"{s2.label} ({s2.net}) on {s1.layer} "
                                    f"(min {c}mm)",
                            location=s1.pts[0]))

    def _different_nets(self, s1, s2):
        n1, n2 = s1.net, s2.net
        if n1 is not None and n2 is not None:
            return n1 != n2
        # unknown net(s): only pads of different footprints are compared
        return s1.kind == "pad" and s2.kind == "pad" and self._owner(s1) != self._owner(s2)

    def _check_courtyards(self, board):
        items = []
        for fpi in board.placements:
            w = fpi.footprint.courtyard_w / 2
            h = fpi.footprint.courtyard_h / 2
            if w <= 0 or h <= 0:
                continue
            corners = [rotate(x, y, fpi.rotation) for x, y in
                       ((-w, -h), (w, -h), (w, h), (-w, h))]
            xs = [fpi.x + p[0] for p in corners]
            ys = [fpi.y + p[1] for p in corners]
            items.append((fpi.ref, fpi.side, min(xs), min(ys), max(xs), max(ys)))
        for i in range(len(items)):
            r1, side1, x1a, y1a, x1b, y1b = items[i]
            for j in range(i + 1, len(items)):
                r2, side2, x2a, y2a, x2b, y2b = items[j]
                if side1 != side2:
                    continue
                if not (x1b < x2a or x2b < x1a or y1b < y2a or y2b < y1a):
                    self.violations.append(DRCViolation(
                        severity="warning", rule="courtyard",
                        message=f"courtyards of {r1} and {r2} overlap"))


def _pad_xy(fpi, pad):
    if hasattr(fpi, "pad_world"):
        return fpi.pad_world(pad)
    return (fpi.x + pad.x, fpi.y + pad.y)


def _segments_distance(s1, s2):
    """Minimum centre-line distance between two segments (0 if they cross)."""
    from .geometry import seg_seg_distance
    return seg_seg_distance((s1.x1, s1.y1), (s1.x2, s1.y2),
                            (s2.x1, s2.y1), (s2.x2, s2.y2))
