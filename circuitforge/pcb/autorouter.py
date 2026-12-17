"""Grid-based maze autorouter (Lee / A*).

How it works:

* The board is sampled on a uniform grid (default 0.25 mm) on every
  routing layer (the outer copper layers; two-layer routing with vias
  when the board has two or more copper layers).
* Each grid point remembers which net's copper sits on it, and which
  nets' *keep-out halos* cover it. A halo is the copper inflated by
  ``trace_width / 2 + clearance``, so a trace centre line on a free grid
  point keeps the clearance to everything of another net. Vias use a
  second halo inflated by ``via_diameter / 2 + clearance``.
* A net is routed as a tree: starting from all grid points of one pad
  (the whole pad area, not just its centre), an A* search over
  (layer, x, y) finds the nearest pad of the same net that is not yet
  connected; that path joins the tree, and the search repeats until every
  pad of the net is connected. Grid points of the net's own pads and
  traces are free for it; other nets' copper and halos are blocked.
* Nets are routed shortest-first (by pad bounding-box half-perimeter).
  Layer changes cost ``via_cost`` grid steps and direction changes a
  small bend penalty, so the router prefers straight single-layer routes.
* Routed paths are turned into :class:`Trace` segments (and :class:`Via`
  objects) on the board.

There is no rip-up and retry: a net that cannot be routed is reported in
``router.failed`` and left in the ratsnest.
"""

import heapq
import math
from typing import Dict, List, Optional, Tuple

import numpy as np

from .trace import Trace
from .geometry import Shape, grid_distance, point_distance


_DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class GridRouter:
    """Lee/A* maze router on a uniform grid."""

    def __init__(self, board, cell=0.25, trace_width=0.25, clearance=None,
                 via_diameter=0.6, via_drill=0.3, layers=None, via_cost=12,
                 bend_cost=0.5, edge_clearance=None, max_expansions=2_000_000):
        self.board = board
        self.cell = float(cell)
        rules = getattr(board, "rules", None)
        self.clearance = float(clearance if clearance is not None
                               else getattr(rules, "min_clearance", 0.2) + 0.05)
        self.edge_clearance = float(edge_clearance if edge_clearance is not None
                                    else getattr(rules, "board_edge_clearance", 0.3))
        self.trace_width = float(trace_width)
        self.via_diameter = float(via_diameter)
        self.via_drill = float(via_drill)
        self.via_cost = float(via_cost)
        self.bend_cost = float(bend_cost)
        self.max_expansions = int(max_expansions)

        cu = board.copper_layer_names() if hasattr(board, "copper_layer_names") \
            else ["F.Cu", "B.Cu"]
        if layers is None:
            layers = [cu[0], cu[-1]] if len(cu) >= 2 else cu[:1]
        self.layers = list(layers)
        self.all_copper = cu

        xs = [p[0] for p in board.outline] or [0, board.width]
        ys = [p[1] for p in board.outline] or [0, board.height]
        self.x0, self.y0 = min(xs), min(ys)
        self.w = int(math.floor((max(xs) - self.x0) / self.cell)) + 1
        self.h = int(math.floor((max(ys) - self.y0) / self.cell)) + 1
        L = len(self.layers)
        self.cu = np.zeros((L, self.h, self.w), dtype=np.int32)      # net id of copper
        self.halo = np.zeros((L, self.h, self.w), dtype=np.int32)    # 0/net id/-1 multi
        self.vhalo = np.zeros((L, self.h, self.w), dtype=np.int32)
        gy, gx = np.mgrid[0:self.h, 0:self.w]
        self._gx = self.x0 + gx * self.cell
        self._gy = self.y0 + gy * self.cell

        self.net_ids: Dict[str, int] = {}
        self.failed: List[str] = []
        self.vias_added = 0
        # legacy attribute: 2-D occupancy of the first layer (1 = blocked)
        self._mark_obstacles()

    @property
    def grid(self):
        return ((self.cu[0] != 0) | (self.halo[0] != 0)).astype(int).tolist()

    # ---- grid helpers ----
    def _nid(self, net):
        key = net if net not in (None, "") else None
        if key is None:
            # unknown net: give every unknown object its own id
            nid = len(self.net_ids) + 1
            self.net_ids[f"__anon{nid}"] = nid
            return nid
        if key not in self.net_ids:
            self.net_ids[key] = len(self.net_ids) + 1
        return self.net_ids[key]

    def to_cell(self, x, y):
        ix = int(round((x - self.x0) / self.cell))
        iy = int(round((y - self.y0) / self.cell))
        return ix, iy

    def to_xy(self, ix, iy):
        return (round(self.x0 + ix * self.cell, 6), round(self.y0 + iy * self.cell, 6))

    def _window(self, shape, extra):
        bx0, by0, bx1, by1 = shape.bbox()
        ix0 = max(0, int(math.floor((bx0 - extra - self.x0) / self.cell)))
        iy0 = max(0, int(math.floor((by0 - extra - self.y0) / self.cell)))
        ix1 = min(self.w - 1, int(math.ceil((bx1 + extra - self.x0) / self.cell)))
        iy1 = min(self.h - 1, int(math.ceil((by1 + extra - self.y0) / self.cell)))
        if ix0 > ix1 or iy0 > iy1:
            return None
        return slice(iy0, iy1 + 1), slice(ix0, ix1 + 1)

    def _mark(self, li, shape, nid, copper=True):
        """Mark a copper shape of net `nid` on routing layer index li."""
        r_trace = self.trace_width / 2 + self.clearance
        r_via = self.via_diameter / 2 + self.clearance
        win = self._window(shape, max(r_trace, r_via) + self.cell)
        if win is None:
            return
        sy, sx = win
        d = grid_distance(self._gx[sy, sx], self._gy[sy, sx], shape)
        if copper:
            cu = self.cu[li][sy, sx]
            inside = d <= 1e-9
            if not inside.any():
                # pad smaller than a grid cell: claim the nearest point
                k = np.unravel_index(np.argmin(d), d.shape)
                inside = np.zeros_like(inside)
                inside[k] = True
            cu[inside & (cu == 0)] = nid
        for arr, r in ((self.halo, r_trace), (self.vhalo, r_via)):
            a = arr[li][sy, sx]
            m = d < r - 1e-9
            a[m & (a == 0)] = nid
            a[m & (a != nid) & (a != 0)] = -1

    def _mark_obstacles(self):
        # board edge keep-out
        r = self.edge_clearance + self.trace_width / 2
        k = int(math.ceil(r / self.cell))
        for arr in (self.halo, self.vhalo):
            arr[:, :k, :] = -1
            arr[:, -k:, :] = -1
            arr[:, :, :k] = -1
            arr[:, :, -k:] = -1
        netmap = self.board.pad_net_map() if hasattr(self.board, "pad_net_map") else {}
        self._pad_info = []   # (placement, pad, shape, net, layer indices)
        for pl in self.board.placements:
            for pad in pl.footprint.pads:
                shape = pl.pad_shape(pad)
                net = pad.net or netmap.get((id(pl), pad.name))
                nid = self._nid(net)
                lis = [i for i, l in enumerate(self.layers)
                       if l in pl.pad_copper_layers(pad, self.all_copper)]
                for li in lis:
                    self._mark(li, shape, nid)
                self._pad_info.append((pl, pad, shape, net, lis))
        for t in self.board.traces:
            for s in t.segments:
                if s.layer in self.layers:
                    nid = self._nid(s.net or t.net)
                    self._mark(self.layers.index(s.layer),
                               Shape([(s.x1, s.y1), (s.x2, s.y2)], r=s.width / 2), nid)
        for v in self.board.vias:
            nid = self._nid(v.net)
            for li in range(len(self.layers)):
                self._mark(li, Shape([(v.x, v.y)], r=v.diameter / 2), nid)

    # ---- passability ----
    def _free(self, li, ix, iy, nid):
        c = self.cu[li, iy, ix]
        if c == nid:
            return True
        if c != 0:
            return False
        h = self.halo[li, iy, ix]
        return h == 0 or h == nid

    def _via_ok(self, ix, iy, nid):
        for li in range(len(self.layers)):
            c = self.cu[li, iy, ix]
            if c != 0 and c != nid:
                return False
            h = self.vhalo[li, iy, ix]
            if h != 0 and h != nid:
                return False
        return True

    # ---- terminals ----
    def _terminal_cells(self, shape, lis, nid):
        cells = set()
        for li in lis:
            win = self._window(shape, self.cell)
            if win is None:
                continue
            sy, sx = win
            sub = self.cu[li][sy, sx]
            ys, xs = np.nonzero(sub == nid)
            d = grid_distance(self._gx[sy, sx][ys, xs], self._gy[sy, sx][ys, xs], shape)
            for y, x, dd in zip(ys, xs, d):
                if dd <= self.cell * 0.5 + 1e-9:
                    cells.add((li, sx.start + int(x), sy.start + int(y)))
        return cells

    def _find_pad(self, xy, net):
        best = None
        for pl, pad, shape, pnet, lis in self._pad_info:
            if net is not None and pnet is not None and pnet != net:
                continue
            d = point_distance(xy[0], xy[1], shape)
            if d <= 1e-6 and (best is None or d < best[0]):
                best = (d, shape, lis)
        if best is None:
            return None
        return best[1], best[2]

    def _terminal_for_point(self, xy, net, nid):
        found = self._find_pad(xy, net)
        if found is not None:
            shape, lis = found
            if lis:
                cells = self._terminal_cells(shape, lis, nid)
                if cells:
                    return cells, shape
        # bare point: make it a terminal on every layer
        ix, iy = self.to_cell(*xy)
        if not (0 <= ix < self.w and 0 <= iy < self.h):
            return set(), None
        shape = Shape([xy], r=0.0)
        for li in range(len(self.layers)):
            if self.cu[li, iy, ix] == 0:
                self.cu[li, iy, ix] = nid
        return {(li, ix, iy) for li in range(len(self.layers))}, shape

    # ---- search ----
    def _astar(self, sources, targets, nid):
        if not sources or not targets:
            return None
        tx = [t[1] for t in targets]
        ty = [t[2] for t in targets]
        bx0, bx1, by0, by1 = min(tx), max(tx), min(ty), max(ty)

        def h(ix, iy):
            dx = max(bx0 - ix, 0, ix - bx1)
            dy = max(by0 - iy, 0, iy - by1)
            return dx + dy

        INF = float("inf")
        best = {}
        prev = {}
        heap = []
        for (li, ix, iy) in sources:
            st = (li, ix, iy, -1)
            best[st] = 0.0
            prev[st] = None
            heapq.heappush(heap, (h(ix, iy), 0.0, st))
        expansions = 0
        nL = len(self.layers)
        while heap:
            f, g, st = heapq.heappop(heap)
            if g > best.get(st, INF):
                continue
            li, ix, iy, d = st
            if (li, ix, iy) in targets:
                path = []
                cur = st
                while cur is not None:
                    path.append(cur[:3])
                    cur = prev[cur]
                path.reverse()
                return path
            expansions += 1
            if expansions > self.max_expansions:
                return None
            for k, (dx, dy) in enumerate(_DIRS):
                nx, ny = ix + dx, iy + dy
                if not (0 <= nx < self.w and 0 <= ny < self.h):
                    continue
                if not self._free(li, nx, ny, nid):
                    continue
                ng = g + 1.0 + (self.bend_cost if d not in (-1, k) else 0.0)
                ns = (li, nx, ny, k)
                if ng < best.get(ns, INF):
                    best[ns] = ng
                    prev[ns] = st
                    heapq.heappush(heap, (ng + h(nx, ny), ng, ns))
            if nL > 1 and self._via_ok(ix, iy, nid):
                for nli in range(nL):
                    if nli == li:
                        continue
                    ns = (nli, ix, iy, -1)
                    ng = g + self.via_cost
                    if ng < best.get(ns, INF):
                        best[ns] = ng
                        prev[ns] = st
                        heapq.heappush(heap, (ng + h(ix, iy), ng, ns))
        return None

    # ---- committing a path ----
    def _commit(self, path, net, nid, trace, start_shape=None, end_shape=None):
        w = self.trace_width
        # collapse into straight runs per layer; layer changes become vias
        runs = []           # (layer index, [cells])
        for li, ix, iy in path:
            if runs and runs[-1][0] == li:
                runs[-1][1].append((ix, iy))
            else:
                runs.append((li, [(ix, iy)]))
        for i in range(1, len(runs)):
            ix, iy = runs[i][1][0]
            x, y = self.to_xy(ix, iy)
            v = self.board.add_via(x, y, net=net, drill=self.via_drill,
                                   diameter=self.via_diameter)
            self.vias_added += 1
            for li in range(len(self.layers)):
                self._mark(li, Shape([(x, y)], r=v.diameter / 2), nid)
        for li, cells in runs:
            layer = self.layers[li]
            pts = [cells[0]]
            for j in range(1, len(cells) - 1):
                a, b, c = cells[j - 1], cells[j], cells[j + 1]
                if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1]):
                    pts.append(b)
            if len(cells) > 1:
                pts.append(cells[-1])
            for a, b in zip(pts, pts[1:]):
                x1, y1 = self.to_xy(*a)
                x2, y2 = self.to_xy(*b)
                trace.add_segment(x1, y1, x2, y2, layer=layer, width=w)
                self._mark(li, Shape([(x1, y1), (x2, y2)], r=w / 2), nid)
            if len(pts) == 1:
                x, y = self.to_xy(*pts[0])
                self._mark(li, Shape([(x, y)], r=w / 2), nid)
        # stubs to pads whose copper does not reach the path ends
        for shape, cell in ((start_shape, path[0]), (end_shape, path[-1])):
            if shape is None:
                continue
            x, y = self.to_xy(cell[1], cell[2])
            if point_distance(x, y, shape) > 1e-6:
                cx = sum(p[0] for p in shape.pts) / len(shape.pts)
                cy = sum(p[1] for p in shape.pts) / len(shape.pts)
                trace.add_segment(x, y, cx, cy, layer=self.layers[cell[0]], width=w)

    # ---- public API ----
    def route_net(self, net_name, points):
        """Route every point/pad in `points` of one net as a tree.

        Returns a list of Trace objects, one per connection made.
        """
        nid = self._nid(net_name)
        terms = []
        for xy in points:
            cells, shape = self._terminal_for_point(xy, net_name, nid)
            if cells:
                terms.append((cells, shape))
        traces = []
        if len(terms) < 2:
            return traces
        tree = set(terms[0][0])
        tree_shape = terms[0][1]
        pending = terms[1:]
        while pending:
            targets = {}
            for idx, (cells, shape) in enumerate(pending):
                for c in cells:
                    targets[c] = idx
            path = self._astar(tree, targets, nid)
            if path is None:
                self.failed.append(net_name)
                break
            idx = targets[tuple(path[-1])]
            cells, shape = pending.pop(idx)
            trace = Trace(net=net_name, layer=self.layers[path[0][0]],
                          width=self.trace_width)
            start_shape = tree_shape if tuple(path[0]) in terms[0][0] else None
            self._commit(path, net_name, nid, trace, start_shape, shape)
            tree.update(path)
            tree.update(cells)
            traces.append(trace)
        return traces

    def route(self, start_xy, end_xy, net_name):
        """Route a single two-point connection. Returns a Trace or None.

        The trace is *not* added to the board (route_netlist does that).
        """
        traces = self.route_net(net_name, [start_xy, end_xy])
        if not traces:
            return None
        return traces[0]

    def route_netlist(self, ratsnest):
        """Route a list of (net, (x1,y1), (x2,y2)) tuples.

        Connections are grouped per net and nets are routed shortest-first.
        Returns the list of Traces added to the board (one per connection).
        """
        nets: Dict[str, List[Tuple[float, float]]] = {}
        for net, a, b in ratsnest:
            pts = nets.setdefault(net, [])
            for p in (tuple(a), tuple(b)):
                if p not in pts:
                    pts.append(p)

        def hpwl(pts):
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            return (max(xs) - min(xs)) + (max(ys) - min(ys))

        out = []
        for net in sorted(nets, key=lambda n: (hpwl(nets[n]), n)):
            for t in self.route_net(net, nets[net]):
                self.board.traces.append(t)
                out.append(t)
        return out
