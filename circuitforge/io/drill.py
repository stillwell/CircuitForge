"""Excellon NC drill file export.

Coordinates are written in millimetres with explicit decimal points
(``METRIC`` + ``FMAT,2``), so no CAM tool has to guess the zero-suppression
or digit format. Pad holes follow the footprint's rotation and side, and Y
is negated to match the Gerber files (see :mod:`circuitforge.io.gerber`).
"""

import time


def _excellon_coord(x):
    """Excellon coordinate in mm with an explicit decimal point."""
    s = f"{x:.4f}".rstrip("0")
    if s.endswith("."):
        s += "0"                       # always keep the decimal point
    return "0.0" if s == "-0.0" else s


def _hole_list(board):
    holes = []   # list of (x, y, diameter, plated)
    for fpi in board.placements:
        for pad in fpi.footprint.pads:
            if pad.is_through_hole:
                if hasattr(fpi, "pad_world"):
                    x, y = fpi.pad_world(pad)
                else:
                    x, y = fpi.x + pad.x, fpi.y + pad.y
                holes.append((x, y, pad.drill_diameter,
                              getattr(pad, "plated", True)))
    for v in board.vias:
        holes.append((v.x, v.y, v.drill, True))
    return holes


def write_excellon(board, path, plated=True):
    """Write an Excellon (.drl) drill file.

    Aggregates all distinct drill diameters from pads + vias into tool slots.
    """
    holes = [h for h in _hole_list(board) if bool(h[3]) == bool(plated)]

    lines = ["M48",
             "; Excellon NC Drill file - CircuitForge",
             f"; Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
             "; #@! TF.FileFunction,%s,1,2,%s" % (("Plated", "PTH") if plated
                                                  else ("NonPlated", "NPTH")),
             "; Format: metric, absolute, decimal point coordinates",
             "FMAT,2",
             "METRIC"]
    if not holes:
        lines += ["%", "M30"]
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    tools = {}
    for (x, y, d, _) in holes:
        tools.setdefault(round(d, 4), len(tools) + 1)
    for diameter, tcode in sorted(tools.items(), key=lambda kv: kv[1]):
        lines.append(f"T{tcode}C{diameter:.3f}")
    lines.append("%")
    lines.append("G90")
    lines.append("G05")
    for diameter, tcode in sorted(tools.items(), key=lambda kv: kv[1]):
        lines.append(f"T{tcode}")
        for (x, y, d, _) in holes:
            if round(d, 4) == diameter:
                lines.append(f"X{_excellon_coord(x)}Y{_excellon_coord(-y)}")
    lines.append("T0")
    lines.append("M30")

    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path
