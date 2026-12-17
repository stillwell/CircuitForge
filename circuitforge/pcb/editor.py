"""Board — top-level PCB container holding placements, traces, vias, zones."""

import copy
from dataclasses import dataclass, field
from typing import List, Tuple, Optional

from .layer import LayerStack
from .footprint import Footprint, FootprintLibrary
from .trace import Trace, Segment
from .via import Via
from .zone import Zone
from .pad import Pad
from .geometry import rotate, pad_shape


_COPPER_FLIP = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}


@dataclass
class Placement:
    """An instance of a footprint placed on the board."""
    ref: str
    footprint: Footprint
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    side: str = "top"            # 'top' | 'bottom'
    value: str = ""

    # Pad coordinates are stored in footprint-local space exactly as KiCad
    # stores them: a bottom-side footprint already has mirrored pads and
    # B.* layers (Board.place does that for library footprints). World
    # position = placement position + rotate(local, placement rotation).

    def to_world(self, lx, ly):
        rx, ry = rotate(lx, ly, self.rotation)
        return (self.x + rx, self.y + ry)

    def pad_world(self, pad):
        """World (x, y) of a pad of this placement."""
        return self.to_world(pad.x, pad.y)

    def pad_angle(self, pad):
        """Total pad orientation in degrees (pad + footprint rotation)."""
        return (float(pad.rotation or 0) + float(self.rotation or 0)) % 360

    def pad_shape(self, pad):
        x, y = self.pad_world(pad)
        return pad_shape(x, y, pad.width, pad.height, pad.shape, self.pad_angle(pad))

    def pad_copper_layers(self, pad, copper_layers=("F.Cu", "B.Cu")):
        """Copper layers a pad has copper on."""
        layer = pad.layer or "F.Cu"
        if pad.is_through_hole or layer in ("*.Cu", "F&B.Cu"):
            return list(copper_layers)
        return [layer]

    def pad_position(self, pad_name):
        p = self.footprint.get_pad(pad_name)
        if p is None:
            raise KeyError(f"pad {pad_name} not in footprint {self.footprint.name}")
        return self.pad_world(p)


class Board:
    """A PCB."""

    def __init__(self, width=100.0, height=80.0, copper_layers=2):
        self.width = width
        self.height = height
        self.layers = LayerStack(copper_layers)
        self.footprint_library = FootprintLibrary()
        self.placements: List[Placement] = []
        self.traces: List[Trace] = []
        self.vias: List[Via] = []
        self.zones: List[Zone] = []
        self.outline: List[Tuple[float, float]] = [
            (0, 0), (width, 0), (width, height), (0, height), (0, 0)
        ]
        self.netlist = None        # link back to source Netlist
        self.title = "Untitled"
        self.rules = None          # DRCRule

    def place(self, ref, footprint_name, x, y, rotation=0, side="top", value=""):
        fp = self.footprint_library.get(footprint_name)
        if fp is None:
            raise KeyError(f"footprint {footprint_name!r} not found")
        # Each placement owns its own copy so per-instance changes (nets,
        # bottom-side mirroring) do not leak into other placements.
        fp = copy.deepcopy(fp)
        if side == "bottom":
            for pad in fp.pads:
                pad.x = -pad.x
                pad.rotation = (-float(pad.rotation or 0)) % 360
                pad.layer = _COPPER_FLIP.get(pad.layer, pad.layer)
            fp.layer = "B.Cu"
        place = Placement(ref=ref, footprint=fp, x=x, y=y, rotation=rotation,
                          side=side, value=value)
        self.placements.append(place)
        return place

    def get_placement(self, ref) -> Optional[Placement]:
        for p in self.placements:
            if p.ref == ref:
                return p
        return None

    def add_trace(self, net, segments, layer="F.Cu", width=0.25):
        t = Trace(net=net, layer=layer, width=width)
        for (x1, y1, x2, y2) in segments:
            t.add_segment(x1, y1, x2, y2)
        self.traces.append(t)
        return t

    def add_via(self, x, y, net=None, drill=0.3, diameter=0.6):
        v = Via(x=x, y=y, drill=drill, diameter=diameter, net=net)
        self.vias.append(v)
        return v

    def add_zone(self, net="GND", layer="F.Cu", polygon=None):
        z = Zone(net=net, layer=layer,
                 polygon=polygon or list(self.outline))
        self.zones.append(z)
        return z

    def copper_layer_names(self):
        return [l.name for l in self.layers.copper()]

    # ---- nets ----
    def _pin_pad(self, placement, ref, pin_name):
        """Footprint pad for a netlist pin: by pad name, else by pin number."""
        pad = placement.footprint.get_pad(str(pin_name))
        if pad is not None or self.netlist is None:
            return pad
        comp = self.netlist.get(ref)
        if comp is None:
            return None
        for pin in comp.pins:
            if pin.name == pin_name and pin.number:
                return placement.footprint.get_pad(str(pin.number))
        return None

    def net_pads(self, include_ground=True):
        """{net_name: [(placement, pad), ...]} from pad.net and the netlist."""
        out = {}
        seen = set()
        for pl in self.placements:
            for pad in pl.footprint.pads:
                if pad.net:
                    out.setdefault(pad.net, []).append((pl, pad))
                    seen.add((pl.ref, pad.name))
        if self.netlist is not None:
            for n in self.netlist.nodes():
                if n.is_ground and not include_ground:
                    continue
                for ref, pin_name in n.pins:
                    pl = self.get_placement(ref)
                    if pl is None:
                        continue
                    pad = self._pin_pad(pl, ref, pin_name)
                    if pad is None or (pl.ref, pad.name) in seen:
                        continue
                    seen.add((pl.ref, pad.name))
                    out.setdefault(n.name, []).append((pl, pad))
        return out

    def pad_net(self, placement, pad):
        """Net name of a placed pad, or None if unknown."""
        if pad.net:
            return pad.net
        for net, items in self._pad_net_cache().items():
            for pl, p in items:
                if pl is placement and p is pad:
                    return net
        return None

    def _pad_net_cache(self):
        return self.net_pads()

    def pad_net_map(self):
        """{(id(placement), pad name): net} for quick lookups."""
        m = {}
        for net, items in self.net_pads().items():
            for pl, pad in items:
                m[(id(pl), pad.name)] = net
        return m

    # ---- ratsnest ----
    def ratsnest(self):
        """Compute the unrouted connections from the linked Netlist.

        Returns a list of (net_name, (x1,y1), (x2,y2)) for each pair.
        Ground nets are left out (they are expected to be poured).
        """
        if self.netlist is None:
            return []
        out = []
        for n in self.netlist.non_ground_nodes():
            positions = []
            for ref, pin_name in n.pins:
                p = self.get_placement(ref)
                if p:
                    pad = self._pin_pad(p, ref, pin_name)
                    if pad is not None:
                        positions.append(p.pad_world(pad))
            for i in range(len(positions) - 1):
                out.append((n.name, positions[i], positions[i + 1]))
        return out

    # ---- summary ----
    def stats(self):
        return {
            "placements": len(self.placements),
            "traces": len(self.traces),
            "segments": sum(len(t.segments) for t in self.traces),
            "vias": len(self.vias),
            "zones": len(self.zones),
            "layers": len(self.layers),
            "copper_layers": len(self.layers.copper()),
        }
