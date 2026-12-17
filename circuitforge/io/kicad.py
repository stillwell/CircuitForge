"""KiCAD S-expression file format I/O.

We target KiCAD v6+ formats:
    .kicad_sch — schematic
    .kicad_pcb — board
    .kicad_sym — symbol library
    .kicad_mod — footprint (single)
    .kicad_pro — project

This is a partial implementation — sufficient to round-trip the major
entities (components, wires, footprints, pads, traces, vias, zones).
Layout-level proprietary features (3D models, custom rules) are passed
through as opaque sexpr lists where possible.
"""

import uuid
import time

from .sexpr import parse, dump, dump_pretty


# ---------------- schematic -----------------------------------------------

def write_kicad_sch(canvas, netlist=None, path=None, title=None):
    """Serialize a SchematicCanvas to KiCAD v6 .kicad_sch format."""
    root = ["kicad_sch", ["version", 20211123], ["generator", "circuitforge"]]
    root.append(["uuid", str(uuid.uuid4())])
    root.append(["paper", "A4"])

    # title block
    tb = ["title_block",
          ["title", title or canvas.placements and "Schematic" or "Untitled"],
          ["date", time.strftime("%Y-%m-%d")],
          ["company", "CircuitForge"]]
    root.append(tb)

    # symbols
    for p in canvas.placements:
        sym = ["symbol",
               ["lib_id", f"local:{p.type_name}"],
               ["at", float(p.x), float(p.y), int(p.rotation)],
               ["uuid", str(uuid.uuid4())],
               ["property", "Reference", p.component_ref,
                ["at", float(p.x), float(p.y - 5), 0]],
               ]
        root.append(sym)

    # wires
    for w in canvas.wires:
        for (x1, y1), (x2, y2) in zip(w.points, w.points[1:]):
            root.append(["wire",
                         ["pts", ["xy", float(x1), float(y1)], ["xy", float(x2), float(y2)]],
                         ["stroke", ["width", 0.0], ["type", "default"]],
                         ["uuid", str(uuid.uuid4())]])

    # net labels
    for lbl in canvas.labels:
        root.append(["label", lbl.name,
                     ["at", float(lbl.x), float(lbl.y), int(lbl.rotation)],
                     ["uuid", str(uuid.uuid4())]])

    text = dump_pretty(root)
    if path:
        with open(path, "w") as f:
            f.write(text + "\n")
    return text


def read_kicad_sch(path):
    """Parse a .kicad_sch file. Returns a SchematicCanvas."""
    from circuitforge.schematic.canvas import SchematicCanvas, PlacedSymbol, NetLabel
    from circuitforge.schematic.wire import Wire

    with open(path) as f:
        root = parse(f.read())
    canvas = SchematicCanvas()
    for item in root[1:]:
        if not isinstance(item, list) or not item:
            continue
        tag = item[0]
        if tag == "symbol":
            lib_id = _find(item, "lib_id", "default:Unknown")
            at = _find(item, "at", [0, 0, 0])
            ref = _find_property(item, "Reference", "U?")
            tname = lib_id.split(":")[-1] if isinstance(lib_id, str) else "Unknown"
            canvas.placements.append(PlacedSymbol(
                component_ref=ref, type_name=tname,
                x=float(at[0]) if len(at) > 0 else 0,
                y=float(at[1]) if len(at) > 1 else 0,
                rotation=int(at[2]) if len(at) > 2 else 0,
            ))
        elif tag == "wire":
            pts = next((p for p in item if isinstance(p, list) and p[0] == "pts"), None)
            if pts:
                points = []
                for sub in pts[1:]:
                    if isinstance(sub, list) and sub[0] == "xy" and len(sub) >= 3:
                        points.append((float(sub[1]), float(sub[2])))
                if points:
                    canvas.wires.append(Wire(points=points))
        elif tag == "label" and len(item) >= 2:
            name = item[1]
            at = _find(item, "at", [0, 0, 0])
            canvas.labels.append(NetLabel(
                name=str(name),
                x=float(at[0]) if len(at) > 0 else 0,
                y=float(at[1]) if len(at) > 1 else 0,
                rotation=int(at[2]) if len(at) > 2 else 0))
    return canvas


# ---------------- PCB -----------------------------------------------------

def _net_table(board):
    """Ordered list of every net name used on the board (index = KiCad id)."""
    names = []

    def add(n):
        if n not in (None, "") and n not in names:
            names.append(n)

    if board.netlist is not None:
        for n in board.netlist.nodes():
            add(n.name)
    if hasattr(board, "net_pads"):
        for n in board.net_pads():
            add(n)
    for t in board.traces:
        add(t.net)
        for sgm in t.segments:
            add(sgm.net)
    for v in board.vias:
        add(v.net)
    for z in board.zones:
        add(z.net)
    return names


def _pad_layers(fpi, pad):
    if pad.is_through_hole or pad.layer in ("*.Cu", "F&B.Cu"):
        return ["*.Cu", "*.Mask"]
    side = (pad.layer or "F.Cu").split(".", 1)[0]
    return [f"{side}.Cu", f"{side}.Paste", f"{side}.Mask"]


_SHAPE_TO_KICAD = {"rounded": "roundrect"}
_SHAPE_FROM_KICAD = {"roundrect": "rounded", "custom": "rect"}


def write_kicad_pcb(board, path=None, title=None):
    """Serialize a Board to .kicad_pcb."""
    root = ["kicad_pcb", ["version", 20221018], ["generator", "circuitforge"]]
    root.append(["general", ["thickness", 1.6]])
    root.append(["paper", "A4"])

    # layers
    layers = ["layers"]
    for i, l in enumerate(board.layers):
        layers.append([l.number, l.name, _kicad_layer_type(l.type_), l.name])
    root.append(layers)

    # setup
    root.append(["setup", ["pad_to_mask_clearance", 0.0]])

    # net listing
    nets = _net_table(board)
    ids = {n: i for i, n in enumerate(nets, start=1)}
    root.append(["net", 0, ""])
    for n in nets:
        root.append(["net", ids[n], n])

    def net_ref(name):
        return ["net", ids[name], name] if name in ids else ["net", 0, ""]

    netmap = board.pad_net_map() if hasattr(board, "pad_net_map") else {}

    # board outline
    for (x1, y1), (x2, y2) in zip(board.outline, board.outline[1:]):
        root.append(["gr_line", ["start", float(x1), float(y1)],
                     ["end", float(x2), float(y2)],
                     ["layer", "Edge.Cuts"], ["width", 0.05]])

    # footprints
    for fpi in board.placements:
        fp = ["footprint", fpi.footprint.name,
              ["layer", "F.Cu" if fpi.side == "top" else "B.Cu"],
              ["at", float(fpi.x), float(fpi.y), float(fpi.rotation)],
              ["tedit", hex(int(time.time()))],
              ["tstamp", str(uuid.uuid4())],
              ["property", "Reference", fpi.ref],
              ["property", "Value", str(fpi.value or "")]]
        for pad in fpi.footprint.pads:
            kind = "thru_hole" if pad.is_through_hole else "smd"
            shape = _SHAPE_TO_KICAD.get(pad.shape.value, pad.shape.value)
            # KiCad stores the pad's absolute orientation (pad + footprint)
            angle = (float(pad.rotation or 0) + float(fpi.rotation or 0)) % 360
            at = ["at", float(pad.x), float(pad.y)] + ([angle] if angle else [])
            entry = ["pad", str(pad.name), kind, shape, at,
                     ["size", float(pad.width), float(pad.height)],
                     ["layers"] + _pad_layers(fpi, pad)]
            if pad.is_through_hole:
                entry.append(["drill", float(pad.drill_diameter)])
            net = pad.net or netmap.get((id(fpi), pad.name))
            if net in ids:
                entry.append(net_ref(net))
            fp.append(entry)
        root.append(fp)

    # traces
    for t in board.traces:
        for s in t.segments:
            root.append(["segment",
                         ["start", float(s.x1), float(s.y1)],
                         ["end",   float(s.x2), float(s.y2)],
                         ["width", float(s.width)],
                         ["layer", s.layer],
                         ["net",   ids.get(s.net or t.net, 0)]])

    # vias
    for v in board.vias:
        root.append(["via",
                     ["at", float(v.x), float(v.y)],
                     ["size", float(v.diameter)],
                     ["drill", float(v.drill)],
                     ["layers", v.layer_from, v.layer_to],
                     ["net", ids.get(v.net, 0)]])

    # zones
    for z in board.zones:
        zone = ["zone",
                ["net", ids.get(z.net, 0)],
                ["net_name", z.net or ""],
                ["layer", z.layer],
                ["clearance", float(z.clearance)],
                ["min_thickness", float(z.min_thickness)]]
        polygon = ["polygon", ["pts"]]
        for (x, y) in z.polygon:
            polygon[1].append(["xy", float(x), float(y)])
        zone.append(polygon)
        root.append(zone)

    text = dump_pretty(root)
    if path:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return text


def _children(node, key):
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def read_kicad_pcb(path):
    """Parse a .kicad_pcb file. Returns a Board (partial — best-effort).

    Reads footprints (reference, side, rotation, pads with shape, size,
    absolute rotation, layers, drill and net), segments, vias, zones,
    the net table and the Edge.Cuts outline.
    """
    from circuitforge.pcb.editor import Board, Placement
    from circuitforge.pcb.footprint import Footprint
    from circuitforge.pcb.pad import Pad, PadShape

    with open(path, encoding="utf-8", errors="replace") as f:
        root = parse(f.read())
    if not isinstance(root, list) or not root or root[0] != "kicad_pcb":
        raise ValueError("not a .kicad_pcb file")
    board = Board(copper_layers=2)

    net_names = {}
    for item in _children(root, "net"):
        if len(item) >= 3 and item[2] != "":
            net_names[item[1]] = str(item[2])

    def net_of(node):
        n = _find(node, "net", None)
        if isinstance(n, list):           # (net 3 "VCC")
            return str(n[1]) if len(n) > 1 and n[1] != "" else net_names.get(n[0])
        if n in (None, 0, ""):
            return None
        return net_names.get(n, str(n) if not isinstance(n, int) else None)

    def num(v, default=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    edge_pts = []
    for item in root[1:]:
        if not isinstance(item, list) or not item:
            continue
        kind = item[0]
        if kind in ("footprint", "module"):
            name = str(item[1]) if len(item) > 1 else "unknown"
            fp = Footprint(name=name)
            at = _find(item, "at", [0, 0, 0])
            at = at if isinstance(at, list) else [at]
            x = num(at[0]) if len(at) > 0 else 0.0
            y = num(at[1]) if len(at) > 1 else 0.0
            rot = num(at[2]) if len(at) > 2 else 0.0
            side = "bottom" if str(_find(item, "layer", "F.Cu")) == "B.Cu" else "top"
            fp.layer = "B.Cu" if side == "bottom" else "F.Cu"
            ref = _find_property(item, "Reference", None)
            if ref is None:
                for t in _children(item, "fp_text"):
                    if len(t) >= 3 and t[1] == "reference":
                        ref = t[2]
                        break
            value = _find_property(item, "Value", "")
            for sub in _children(item, "pad"):
                if len(sub) < 4:
                    continue
                pname = str(sub[1])
                pkind = str(sub[2])
                shape_str = _SHAPE_FROM_KICAD.get(str(sub[3]), str(sub[3]))
                pat = _find(sub, "at", [0, 0])
                pat = pat if isinstance(pat, list) else [pat]
                psize = _find(sub, "size", [1, 1])
                psize = psize if isinstance(psize, list) else [psize, psize]
                drill = _find(sub, "drill", 0.0)
                if isinstance(drill, list):       # (drill oval 1 2) / (drill 1 (offset ..))
                    nums = [d for d in drill if isinstance(d, (int, float))]
                    drill = nums[0] if nums else 0.0
                try:
                    shape = PadShape(shape_str)
                except ValueError:
                    shape = PadShape.RECT
                layers_node = _find(sub, "layers", [])
                layer_list = [str(l) for l in (layers_node if isinstance(layers_node, list)
                                               else [layers_node])]
                if pkind in ("thru_hole", "np_thru_hole") or "*.Cu" in layer_list \
                        or ("F.Cu" in layer_list and "B.Cu" in layer_list):
                    layer = "*.Cu"
                elif "B.Cu" in layer_list:
                    layer = "B.Cu"
                else:
                    layer = "F.Cu"
                pad_abs = num(pat[2]) if len(pat) > 2 else rot
                pad = Pad(
                    name=pname,
                    x=num(pat[0]) if len(pat) > 0 else 0.0,
                    y=num(pat[1]) if len(pat) > 1 else 0.0,
                    width=num(psize[0], 1.0),
                    height=num(psize[1] if len(psize) > 1 else psize[0], 1.0),
                    shape=shape,
                    drill_diameter=num(drill) if pkind in ("thru_hole", "np_thru_hole") else 0.0,
                    layer=layer,
                    rotation=(pad_abs - rot) % 360,
                    net=net_of(sub),
                )
                if pkind == "np_thru_hole":
                    pad.plated = False
                fp.pads.append(pad)
            board.placements.append(Placement(ref=str(ref or "U?"), footprint=fp,
                                              x=x, y=y, rotation=rot, side=side,
                                              value=str(value)))
        elif kind == "segment":
            start = _find(item, "start", [0, 0])
            end = _find(item, "end", [0, 0])
            width = _find(item, "width", 0.25)
            layer = _find(item, "layer", "F.Cu")
            t = board.add_trace(net_of(item) or "", [(num(start[0]), num(start[1]),
                                                     num(end[0]), num(end[1]))],
                                layer=str(layer), width=num(width, 0.25))
            for sgm in t.segments:
                sgm.layer = str(layer)
                sgm.width = num(width, 0.25)
        elif kind == "via":
            at = _find(item, "at", [0, 0])
            drill = _find(item, "drill", 0.3)
            size = _find(item, "size", 0.6)
            board.add_via(num(at[0]), num(at[1]), net=net_of(item),
                          drill=num(drill, 0.3), diameter=num(size, 0.6))
        elif kind == "zone":
            pts = []
            for poly in _children(item, "polygon"):
                for ptsnode in _children(poly, "pts"):
                    for xy in _children(ptsnode, "xy"):
                        if len(xy) >= 3:
                            pts.append((num(xy[1]), num(xy[2])))
            layer = _find(item, "layer", "F.Cu")
            name = _find(item, "net_name", None)
            z = board.add_zone(net=str(name) if name not in (None, "") else net_of(item),
                               layer=str(layer), polygon=pts)
            z.clearance = num(_find(item, "clearance", z.clearance), z.clearance)
        elif kind in ("gr_line", "gr_rect", "gr_poly") and \
                str(_find(item, "layer", "")) == "Edge.Cuts":
            for key in ("start", "end"):
                p = _find(item, key, None)
                if isinstance(p, list) and len(p) >= 2:
                    edge_pts.append((num(p[0]), num(p[1])))
            for ptsnode in _children(item, "pts"):
                for xy in _children(ptsnode, "xy"):
                    if len(xy) >= 3:
                        edge_pts.append((num(xy[1]), num(xy[2])))
    if edge_pts:
        x0 = min(p[0] for p in edge_pts); x1 = max(p[0] for p in edge_pts)
        y0 = min(p[1] for p in edge_pts); y1 = max(p[1] for p in edge_pts)
        if x1 > x0 and y1 > y0:
            board.outline = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
            board.width, board.height = x1, y1
    return board


# ---------------- symbol & footprint libraries ----------------------------

def write_kicad_sym(symbol, name=None):
    """Serialize a Symbol to a single .kicad_sym entry."""
    name = name or symbol.name
    root = ["kicad_symbol_lib", ["version", 20211014], ["generator", "circuitforge"],
            ["symbol", name]]
    sym = root[3]
    for prim in symbol.primitives:
        if prim.kind == "line" and len(prim.points) >= 2:
            (x1, y1), (x2, y2) = prim.points[:2]
            sym.append(["polyline",
                        ["pts", ["xy", x1, y1], ["xy", x2, y2]],
                        ["stroke", ["width", 0.254], ["type", "default"]]])
        elif prim.kind == "rect" and len(prim.points) >= 2:
            (x1, y1), (x2, y2) = prim.points[:2]
            sym.append(["rectangle", ["start", x1, y1], ["end", x2, y2]])
        elif prim.kind == "circle" and prim.points:
            cx, cy = prim.points[0]
            sym.append(["circle", ["center", cx, cy], ["radius", prim.radius]])
    return dump_pretty(root)


def write_kicad_mod(footprint, path=None):
    """Serialize a Footprint to .kicad_mod."""
    root = ["module", footprint.name,
            ["layer", "F.Cu"],
            ["tedit", hex(int(time.time()))]]
    for pad in footprint.pads:
        kind = "thru_hole" if pad.is_through_hole else "smd"
        root.append(["pad", pad.name, kind, pad.shape.value,
                     ["at", float(pad.x), float(pad.y)],
                     ["size", float(pad.width), float(pad.height)],
                     ["layers", pad.layer]] +
                    ([["drill", float(pad.drill_diameter)]] if pad.is_through_hole else []))
    text = dump_pretty(root)
    if path:
        with open(path, "w") as f:
            f.write(text + "\n")
    return text


# ---------------- helpers -------------------------------------------------

def _find(node, key, default):
    for child in node:
        if isinstance(child, list) and len(child) >= 2 and child[0] == key:
            return child[1:] if len(child) > 2 else child[1]
    return default


def _find_property(node, prop_name, default):
    for child in node:
        if (isinstance(child, list) and len(child) >= 3
                and child[0] == "property" and child[1] == prop_name):
            return child[2]
    return default


def _net_id(board, net_name):
    if board.netlist is None or net_name is None:
        return 0
    for i, n in enumerate(board.netlist.non_ground_nodes(), start=1):
        if n.name == net_name:
            return i
    return 0


def _kicad_layer_type(type_):
    return {
        "copper": "signal", "silk": "user", "mask": "user",
        "paste": "user", "drawing": "user", "edge": "user",
        "mechanical": "user"
    }.get(type_, "user")
