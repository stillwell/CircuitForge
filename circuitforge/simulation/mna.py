"""Modified Nodal Analysis (MNA) matrix builder.

We solve

    [ G  B ] [v]   [ I ]
    [ C  D ] [j] = [ E ]

where
    G — node-to-node conductance (N×N)
    B — incidence of voltage sources / extra-current devices (N×M)
    C — typically B.T
    D — extra constraints (M×M, often zero)
    v — unknown node voltages (N)
    j — unknown currents through voltage-defined devices (M)
    I — current source vector (N)
    E — voltage source vector (M)

N = number of non-ground nodes.  M = number of extra-current variables.

This is the textbook formulation (Ho/Ruehli/Brennan 1975) and matches what
SPICE-derived simulators do under the hood.
"""

import numpy as np


class StampingContext:
    """Passed to each component's stamp() method.

    Provides indexed access to the MNA matrix blocks and helpers for
    looking up node indices.
    """

    __slots__ = ("G", "B", "C", "D", "I", "E", "_node_map", "_next_extra",
                 "n_nodes", "n_extra", "complex_mode", "_extra_by_ref")

    def __init__(self, n_nodes, n_extra, node_map, complex_mode=False):
        dtype = complex if complex_mode else float
        self.n_nodes = n_nodes
        self.n_extra = n_extra
        size = n_nodes + n_extra
        self.G = np.zeros((size, size), dtype=dtype)  # combined system
        self.B = self.G                                # alias for clarity
        self.C = self.G
        self.D = self.G
        self.I = np.zeros(size, dtype=dtype)
        self.E = self.I
        self._node_map = node_map
        self._next_extra = n_nodes
        self.complex_mode = complex_mode
        self._extra_by_ref = {}

    def copy(self):
        """A copy of this context (matrix and right-hand side), so a fixed
        linear part can be stamped once and reused for every Newton
        iteration."""
        c = StampingContext.__new__(StampingContext)
        c.n_nodes = self.n_nodes
        c.n_extra = self.n_extra
        c.G = self.G.copy()
        c.B = c.C = c.D = c.G
        c.I = self.I.copy()
        c.E = c.I
        c._node_map = self._node_map
        c._next_extra = self._next_extra
        c.complex_mode = self.complex_mode
        c._extra_by_ref = self._extra_by_ref
        return c

    def extra_row(self, ref):
        """Row of the first auxiliary current of the component named `ref`
        (case-insensitive), e.g. the branch current of a voltage source that
        a CCVS or CCCS senses. Raises KeyError if there is none."""
        k = self._extra_by_ref.get(str(ref).upper())
        if k is None:
            raise KeyError(ref)
        return k

    def node(self, name):
        """Return matrix row index for a net name, or None for ground."""
        if name is None:
            return None
        if name in ("0", "gnd", "GND", "ground", "Ground", "VSS", "vss"):
            return None
        return self._node_map.get(name)

    def alloc_extra(self):
        """Reserve one row/column for an auxiliary current variable."""
        k = self._next_extra
        self._next_extra += 1
        return k

    def stamp_conductance(self, a, b, g):
        """Stamp a conductance g between nodes a and b (indices or None)."""
        if a is not None:
            self.G[a, a] += g
        if b is not None:
            self.G[b, b] += g
        if a is not None and b is not None:
            self.G[a, b] -= g
            self.G[b, a] -= g

    def stamp_current(self, src, dst, i):
        """Stamp a current source of value i flowing from src to dst."""
        if src is not None:
            self.I[src] -= i
        if dst is not None:
            self.I[dst] += i

    def stamp_voltage_source(self, a, b, v, k):
        """Stamp a voltage source v between a and b using extra-current row k.

        The branch current j flows from a (positive terminal) to b.
        """
        if a is not None:
            self.G[a, k] += 1.0
            self.G[k, a] += 1.0
        if b is not None:
            self.G[b, k] -= 1.0
            self.G[k, b] -= 1.0
        self.I[k] += v

    def stamp_vccs(self, a, b, c, d, gm):
        """Voltage-Controlled Current Source: current from a→b proportional to V(c)-V(d).

            I(a,b) = gm * (V(c) - V(d))
        """
        if a is not None and c is not None:
            self.G[a, c] += gm
        if a is not None and d is not None:
            self.G[a, d] -= gm
        if b is not None and c is not None:
            self.G[b, c] -= gm
        if b is not None and d is not None:
            self.G[b, d] += gm


class MNABuilder:
    """Assembles an MNA system from a Netlist."""

    def __init__(self, netlist):
        self.netlist = netlist
        self.node_map = netlist.node_index_map()
        self.n_nodes = len(self.node_map)
        self.n_extra = netlist.count_extra_currents()
        # reverse map for results
        self.index_to_node = {v: k for k, v in self.node_map.items()}
        # Each component owns a fixed block of auxiliary-current rows. Giving
        # every component the same rows on every build keeps devices that
        # cache their row (voltage sources, inductors) and devices that ask
        # for a fresh row each time (VCVS, op-amps) from ever colliding.
        self._extra_base = {}
        self._extra_by_ref = {}
        k = self.n_nodes
        for comp in netlist.components:
            self._extra_base[id(comp)] = k
            n = comp.num_extra_currents()
            if n and comp.ref:
                self._extra_by_ref.setdefault(str(comp.ref).upper(), k)
            k += n

    def new_context(self, complex_mode=False):
        ctx = StampingContext(self.n_nodes, self.n_extra, self.node_map, complex_mode)
        ctx._extra_by_ref = self._extra_by_ref
        return ctx

    def stamp_one(self, ctx, comp, fn):
        """Run fn() (which stamps `comp` into ctx) with comp's own rows."""
        ctx._next_extra = self._extra_base.get(id(comp), ctx._next_extra)
        fn()

    def build(self, complex_mode=False, callback=None, only=None):
        """Build (and return) the MNA system. `callback(ctx, component)` lets
        callers override stamping (used for transient & AC). `only`, if
        given, is a predicate choosing which components to stamp."""
        ctx = self.new_context(complex_mode)
        for comp in self.netlist.components:
            if only is not None and not only(comp):
                continue
            ctx._next_extra = self._extra_base[id(comp)]
            if callback is not None:
                callback(ctx, comp)
            else:
                comp.stamp(ctx)
        return ctx

    def solve(self, ctx):
        """Solve the assembled system. Returns the solution vector."""
        try:
            return np.linalg.solve(ctx.G, ctx.I)
        except np.linalg.LinAlgError:
            # Singular: fall back to least-squares (gives some result for diagnosis)
            sol, *_ = np.linalg.lstsq(ctx.G, ctx.I, rcond=None)
            return sol

    def unpack(self, solution):
        """Map a raw solution vector back to {node_name: value}."""
        result = {"0": 0.0}
        for i, name in self.index_to_node.items():
            result[name] = solution[i]
        return result
