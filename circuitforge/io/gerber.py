"""Gerber RS-274X (X2 attributes) export.

Generates one Gerber file per layer:

* copper layers: traces, pads (real rectangle / obround / circle
  apertures, rotated with their footprint), vias, and copper zones as
  G36/G37 regions. A zone is drawn first, then the copper of every other
  net is knocked out of it with clear polarity (zone clearance), then all
  pads and traces are drawn on top. Same-net pads connect solidly (no
  thermal reliefs) and isolated islands are not removed.
* solder mask: one opening per pad, expanded by the pad's
  ``solder_mask_margin`` (vias are tented).
* solder paste: SMD pads only, adjusted by ``solder_paste_margin``.
* Edge.Cuts: the board outline.

Board coordinates use KiCad's Y-down convention; Gerber is Y-up, so Y is
negated on output (as KiCad does) — otherwise the board comes out
mirrored. The drill file uses the same transform.
"""

import math
import os
import time

from circuitforge.pcb.geometry import rotate


_FOOTER = "M02*\n"

_FILE_FUNCTION = {
    "F.Cu": "Copper,L1,Top", "B.Cu": "Copper,L{n},Bot",
    "F.Mask": "Soldermask,Top", "B.Mask": "Soldermask,Bot",
    "F.Paste": "Paste,Top", "B.Paste": "Paste,Bot",
    "F.SilkS": "Legend,Top", "B.SilkS": "Legend,Bot",
    "Edge.Cuts": "Profile,NP",
}


def _gerber_coord(x):
    """Convert mm float to 4.6 fixed-point string (Gerber format)."""
    return f"{int(round(x * 1_000_000))}"


def _xy(x, y):
    # Y-down board -> Y-up Gerber
    return f"X{_gerber_coord(x)}Y{_gerber_coord(-y)}"


def _fmt(v):
    return f"{v:.6f}".rstrip("0").rstrip(".") if v else "0"


class _Writer:
    def __init__(self):
        self.apertures = {}       # key -> code
        self.macros = []          # macro definition strings
        self.next_code = 10
        self.body = []
        self.current = None
        self.polarity = "D"

    def aperture(self, key):
        if key in self.apertures:
            return self.apertures[key]
        code = self.next_code
        self.next_code += 1
        self.apertures[key] = code
        if key[0] in ("RR", "OR"):
            self.macros.append(_macro(key, code))
        return code

    def select(self, key):
        code = self.aperture(key)
        if self.current != code:
            self.body.append(f"D{code}*")
            self.current = code

    def set_polarity(self, pol):
        if pol != self.polarity:
            self.body.append(f"%LP{pol}*%")
            self.polarity = pol

    def segment(self, x1, y1, x2, y2, width):
        width = max(width, 0.001)
        self.select(("C", round(width, 6)))
        self.body.append(f"{_xy(x1, y1)}D02*")
        self.body.append(f"{_xy(x2, y2)}D01*")

    def flash_circle(self, x, y, d):
        self.select(("C", round(max(d, 0.001), 6)))
        self.body.append(f"{_xy(x, y)}D03*")

    def flash_pad(self, x, y, w, h, shape, angle, grow=0.0):
        """Flash a pad (shape 'circle'|'rect'|'oval'|...) rotated by angle."""
        w = max(w + 2 * grow, 0.001)
        h = max(h + 2 * grow, 0.001)
        angle = float(angle or 0) % 360
        if shape == "circle" or (shape == "oval" and abs(w - h) < 1e-9):
            self.flash_circle(x, y, min(w, h) if shape == "oval" else w)
            return
        quarter = abs(angle - round(angle / 90) * 90) < 1e-6
        if quarter:
            if int(round(angle / 90)) % 2 == 1:
                w, h = h, w
            kind = "O" if shape == "oval" else "R"
            self.select((kind, round(w, 6), round(h, 6)))
        else:
            kind = "OR" if shape == "oval" else "RR"
            self.select((kind, round(w, 6), round(h, 6), round(angle, 4)))
        self.body.append(f"{_xy(x, y)}D03*")

    def region(self, polygon):
        pts = list(polygon)
        if len(pts) < 3:
            return
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        self.body.append("G36*")
        self.body.append(f"{_xy(*pts[0])}D02*")
        for p in pts[1:]:
            self.body.append(f"{_xy(*p)}D01*")
        self.body.append("G37*")

    def aperture_defs(self):
        out = list(self.macros)
        for key, code in sorted(self.apertures.items(), key=lambda kv: kv[1]):
            kind = key[0]
            if kind == "C":
                out.append(f"%ADD{code}C,{key[1]:.6f}*%")
            elif kind == "R":
                out.append(f"%ADD{code}R,{key[1]:.6f}X{key[2]:.6f}*%")
            elif kind == "O":
                out.append(f"%ADD{code}O,{key[1]:.6f}X{key[2]:.6f}*%")
            else:
                out.append(f"%ADD{code}{_macro_name(key, code)}*%")
        return out


def _macro_name(key, code):
    return f"{'ROTRECT' if key[0] == 'RR' else 'ROTOBR'}{code}"


def _macro(key, code):
    """Aperture macro for a rectangle / obround at an arbitrary angle.

    Gerber rotation is counter-clockwise in Y-up space, which matches the
    on-screen counter-clockwise footprint rotation in Y-down board space.
    """
    _, w, h, a = key
    name = _macro_name(key, code)
    if key[0] == "RR":
        return f"%AM{name}*21,1,{_fmt(w)},{_fmt(h)},0,0,{_fmt(a)}*%"
    # obround: centre-line rectangle plus two end circles, all rotated
    if w >= h:
        body_w, d = w - h, h
        c1, c2 = (-(w - h) / 2, 0.0), ((w - h) / 2, 0.0)
        rw, rh = body_w, d
    else:
        body_w, d = h - w, w
        c1, c2 = (0.0, -(h - w) / 2), (0.0, (h - w) / 2)
        rw, rh = d, body_w
    return (f"%AM{name}*"
            f"21,1,{_fmt(rw)},{_fmt(rh)},0,0,{_fmt(a)}*"
            f"1,1,{_fmt(d)},{_fmt(c1[0])},{_fmt(c1[1])},{_fmt(a)}*"
            f"1,1,{_fmt(d)},{_fmt(c2[0])},{_fmt(c2[1])},{_fmt(a)}*%")


def _header(layer_name, board):
    n_cu = max(2, len([l for l in board.layers if l.type_ == "copper"]))
    func = _FILE_FUNCTION.get(layer_name)
    lines = ["G04 CircuitForge Gerber RS-274X export*",
             "%TF.GenerationSoftware,Enlightec,CircuitForge*%"]
    if func:
        lines.append(f"%TF.FileFunction,{func.format(n=n_cu)}*%")
        if layer_name.endswith(".Cu"):
            lines.append("%TF.FilePolarity,Positive*%")
        elif layer_name.endswith(".Mask"):
            lines.append("%TF.FilePolarity,Negative*%")
    lines += ["%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "G75*", "G01*"]
    return "\n".join(lines) + "\n"


def _side_of(layer_name):
    return layer_name.split(".", 1)[0]          # 'F' | 'B' | 'In1' ...


def _pad_items(board):
    """Yield (placement, pad, x, y, angle, copper_layers, net)."""
    cu_names = [l.name for l in board.layers if l.type_ == "copper"]
    netmap = board.pad_net_map() if hasattr(board, "pad_net_map") else {}
    for fpi in board.placements:
        for pad in fpi.footprint.pads:
            if hasattr(fpi, "pad_world"):
                x, y = fpi.pad_world(pad)
                angle = fpi.pad_angle(pad)
                layers = fpi.pad_copper_layers(pad, cu_names)
            else:                           # duck-typed placements
                x, y = fpi.x + pad.x, fpi.y + pad.y
                angle = pad.rotation
                layers = cu_names if pad.is_through_hole else [pad.layer]
            net = pad.net or netmap.get((id(fpi), pad.name))
            yield fpi, pad, x, y, angle, layers, net


def write_gerber(board, layer_name, path):
    """Write one Gerber file for a single layer."""
    w = _Writer()
    is_copper = layer_name.endswith(".Cu")
    pads = list(_pad_items(board))

    if is_copper:
        # 1) copper zones as regions, with other nets knocked out
        for z in getattr(board, "zones", []):
            if z.layer != layer_name or len(z.polygon) < 3 or z.fill_mode == "none":
                continue
            w.set_polarity("D")
            w.region(z.polygon)
            c = float(z.clearance or 0.0)
            w.set_polarity("C")
            for fpi, pad, x, y, angle, layers, net in pads:
                if layer_name in layers and net != z.net:
                    w.flash_pad(x, y, pad.width, pad.height, pad.shape.value, angle, grow=c)
            for t in board.traces:
                for s in t.segments:
                    if s.layer == layer_name and (s.net or t.net) != z.net:
                        w.segment(s.x1, s.y1, s.x2, s.y2, s.width + 2 * c)
            for v in board.vias:
                if v.net != z.net:
                    w.flash_circle(v.x, v.y, v.diameter + 2 * c)
            w.set_polarity("D")

        # 2) traces
        for t in board.traces:
            for s in t.segments:
                if s.layer == layer_name:
                    w.segment(s.x1, s.y1, s.x2, s.y2, s.width)
        # 3) pads
        for fpi, pad, x, y, angle, layers, net in pads:
            if layer_name in layers:
                w.flash_pad(x, y, pad.width, pad.height, pad.shape.value, angle)
        # 4) vias appear on every copper layer they span (through vias: all)
        for v in board.vias:
            w.flash_circle(v.x, v.y, v.diameter)

    elif layer_name.endswith(".Mask"):
        side = _side_of(layer_name)
        for fpi, pad, x, y, angle, layers, net in pads:
            if f"{side}.Cu" in layers:
                margin = getattr(pad, "solder_mask_margin", 0.05) or 0.0
                w.flash_pad(x, y, pad.width, pad.height, pad.shape.value, angle,
                            grow=margin)

    elif layer_name.endswith(".Paste"):
        side = _side_of(layer_name)
        for fpi, pad, x, y, angle, layers, net in pads:
            if pad.is_through_hole or f"{side}.Cu" not in layers:
                continue
            margin = getattr(pad, "solder_paste_margin", 0.0) or 0.0
            w.flash_pad(x, y, pad.width, pad.height, pad.shape.value, angle,
                        grow=margin)

    elif layer_name == "Edge.Cuts":
        outline_pts = board.outline
        for (x1, y1), (x2, y2) in zip(outline_pts, outline_pts[1:]):
            w.segment(x1, y1, x2, y2, 0.05)

    text = (_header(layer_name, board)
            + f"G04 Layer: {layer_name}*\n"
            + f"G04 Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}*\n"
            + "\n".join(w.aperture_defs()) + "\n"
            + "\n".join(w.body) + ("\n" if w.body else "")
            + _FOOTER)
    with open(path, "w") as f:
        f.write(text)
    return path


def write_gerber_set(board, output_dir):
    """Write all enabled layers to <output_dir> as a Gerber zip-ready set."""
    os.makedirs(output_dir, exist_ok=True)
    paths = []
    extension_map = {
        "F.Cu": "GTL", "B.Cu": "GBL",
        "F.SilkS": "GTO", "B.SilkS": "GBO",
        "F.Mask": "GTS", "B.Mask": "GBS",
        "F.Paste": "GTP", "B.Paste": "GBP",
        "Edge.Cuts": "GKO",
    }
    for layer in board.layers:
        if not layer.enabled:
            continue
        ext = extension_map.get(layer.name, "GBR")
        safe = layer.name.replace(".", "_")
        path = os.path.join(output_dir, f"board-{safe}.{ext}")
        write_gerber(board, layer.name, path)
        paths.append(path)
    return paths
