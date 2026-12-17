"""Small 2-D geometry kit shared by Gerber export, DRC and the autorouter.

Board coordinates are millimetres with the Y axis pointing *down* (KiCad
convention). A positive rotation turns a footprint counter-clockwise as
seen on screen, which is

    x' =  x cos(a) + y sin(a)
    y' = -x sin(a) + y cos(a)

Every copper object is represented as a *shape*: a convex polygon (1 point,
2 points or more) inflated by a radius. A round pad is one point with
radius d/2, an oval pad or a trace segment is two points with a radius, a
rectangular pad is four corners with radius 0. The distance between two
shapes is the polygon distance minus both radii.
"""

import math
from dataclasses import dataclass
from typing import List, Tuple


Point = Tuple[float, float]


def rotate(x, y, angle_deg):
    """Rotate a local point by `angle_deg` (KiCad sense, Y down)."""
    if not angle_deg:
        return x, y
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    # snap exact multiples of 90 degrees to avoid 1e-17 noise
    if abs(angle_deg) % 90 == 0:
        c, s = round(c), round(s)
    return x * c + y * s, -x * s + y * c


@dataclass
class Shape:
    pts: List[Point]
    r: float = 0.0
    layer: str = ""
    net: object = None
    kind: str = ""            # 'pad' | 'trace' | 'via'
    label: str = ""

    def bbox(self):
        xs = [p[0] for p in self.pts]
        ys = [p[1] for p in self.pts]
        return (min(xs) - self.r, min(ys) - self.r, max(xs) + self.r, max(ys) + self.r)


def _pt_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _cross(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segs_intersect(a, b, c, d):
    d1 = _cross(c[0], c[1], d[0], d[1], a[0], a[1])
    d2 = _cross(c[0], c[1], d[0], d[1], b[0], b[1])
    d3 = _cross(a[0], a[1], b[0], b[1], c[0], c[1])
    d4 = _cross(a[0], a[1], b[0], b[1], d[0], d[1])
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return True
    return False


def seg_seg_distance(a, b, c, d):
    if _segs_intersect(a, b, c, d):
        return 0.0
    return min(_pt_seg(a[0], a[1], c[0], c[1], d[0], d[1]),
               _pt_seg(b[0], b[1], c[0], c[1], d[0], d[1]),
               _pt_seg(c[0], c[1], a[0], a[1], b[0], b[1]),
               _pt_seg(d[0], d[1], a[0], a[1], b[0], b[1]))


def _edges(pts):
    if len(pts) == 1:
        return [(pts[0], pts[0])]
    if len(pts) == 2:
        return [(pts[0], pts[1])]
    return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]


def point_in_convex(px, py, pts):
    if len(pts) < 3:
        return False
    sign = 0
    for (x1, y1), (x2, y2) in _edges(pts):
        c = _cross(x1, y1, x2, y2, px, py)
        if c != 0:
            s = 1 if c > 0 else -1
            if sign == 0:
                sign = s
            elif s != sign:
                return False
    return True


def polygon_distance(p1, p2):
    """Distance between two convex polygons (0 when they overlap)."""
    if point_in_convex(p1[0][0], p1[0][1], p2) or point_in_convex(p2[0][0], p2[0][1], p1):
        return 0.0
    best = float("inf")
    for a, b in _edges(p1):
        for c, d in _edges(p2):
            dd = seg_seg_distance(a, b, c, d)
            if dd < best:
                best = dd
                if best == 0:
                    return 0.0
    return best


def shape_distance(s1, s2):
    """Edge-to-edge copper distance between two shapes (negative = overlap)."""
    return polygon_distance(s1.pts, s2.pts) - s1.r - s2.r


def point_distance(px, py, shape):
    """Distance from a point to a shape's copper edge (<= 0 inside)."""
    pts = shape.pts
    if len(pts) >= 3 and point_in_convex(px, py, pts):
        return -shape.r
    best = min(_pt_seg(px, py, a[0], a[1], b[0], b[1]) for a, b in _edges(pts))
    return best - shape.r


# ---- vectorised versions (numpy) used by the router ----------------------

def grid_distance(xs, ys, shape):
    """Distance from each (xs, ys) grid point to `shape` (numpy arrays)."""
    import numpy as np
    pts = shape.pts

    def seg_d(x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        if L2 == 0:
            return np.hypot(xs - x1, ys - y1)
        t = np.clip(((xs - x1) * dx + (ys - y1) * dy) / L2, 0.0, 1.0)
        return np.hypot(xs - (x1 + t * dx), ys - (y1 + t * dy))

    d = None
    for a, b in _edges(pts):
        e = seg_d(a[0], a[1], b[0], b[1])
        d = e if d is None else np.minimum(d, e)
    if len(pts) >= 3:
        pos = np.zeros_like(xs, dtype=bool)
        neg = np.zeros_like(xs, dtype=bool)
        for (x1, y1), (x2, y2) in _edges(pts):
            c = (x2 - x1) * (ys - y1) - (y2 - y1) * (xs - x1)
            pos |= c > 0
            neg |= c < 0
        inside = ~(pos & neg)
        d = np.where(inside, 0.0, d)
    return d - shape.r


# ---- pad shapes --------------------------------------------------------

def pad_shape(cx, cy, width, height, shape_name, angle):
    """Shape for a pad centred at (cx, cy) with total rotation `angle`."""
    w, h = float(width), float(height)
    name = getattr(shape_name, "value", shape_name)
    if name == "circle" or (name == "oval" and abs(w - h) < 1e-9):
        return Shape([(cx, cy)], r=min(w, h) / 2)
    if name == "oval":
        if w >= h:
            half = (w - h) / 2
            a, b = rotate(-half, 0, angle), rotate(half, 0, angle)
            r = h / 2
        else:
            half = (h - w) / 2
            a, b = rotate(0, -half, angle), rotate(0, half, angle)
            r = w / 2
        return Shape([(cx + a[0], cy + a[1]), (cx + b[0], cy + b[1])], r=r)
    # rect, rounded (roundrect), trapezoid -> rectangle envelope
    corners = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    out = []
    for x, y in corners:
        rx, ry = rotate(x, y, angle)
        out.append((cx + rx, cy + ry))
    return Shape(out, r=0.0)


def segment_shape(seg):
    return Shape([(seg.x1, seg.y1), (seg.x2, seg.y2)], r=seg.width / 2)


def via_shape(v):
    return Shape([(v.x, v.y)], r=v.diameter / 2)
