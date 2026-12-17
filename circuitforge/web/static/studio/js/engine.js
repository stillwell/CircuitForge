/*
 * CircuitForge Studio — real-time circuit simulation engine.
 *
 * Copyright (C) 2026 Robert Andrew Stillwell / Enlightec Ltd.
 *
 * This file is part of CircuitForge.  CircuitForge is free software: you can
 * redistribute it and/or modify it under the terms of the GNU General Public
 * License as published by the Free Software Foundation, either version 3 of
 * the License, or (at your option) any later version.  See LICENSE.
 *
 * Method
 * ------
 * Modified Nodal Analysis (MNA) solved with dense LU decomposition and
 * partial pivoting.  Reactive parts use trapezoidal (default) or backward
 * Euler companion models.  Nonlinear parts are linearised every Newton
 * iteration; p-n junction voltages are limited with the SPICE3 "pnjlim"
 * algorithm.  When Newton fails the time step is halved and retried, and it
 * grows back after a run of easy steps.  Wires are merged into nodes with a
 * union-find pass, and the current in each wire is recovered afterwards by
 * KCL over a spanning tree, so wires never enlarge the matrix.
 *
 * The overall organisation (element stamp/startIteration/doStep/stepFinished
 * life cycle, junction limiting, gmin stepping driven by the iteration count,
 * time-step halving) follows the design of CircuitJS1 by Paul Falstad and
 * Iain Sharp (GPL-2.0-or-later, https://github.com/sharpie7/circuitjs1),
 * which in turn follows SPICE3.  The code here is a fresh implementation;
 * see THIRD_PARTY_NOTICES.md.
 */
(function (root) {
  "use strict";

  var CF = root.CircuitForge = root.CircuitForge || {};

  // ------------------------------------------------------------------
  // Units
  // ------------------------------------------------------------------
  var SCALE = {
    t: 1e12, g: 1e9, meg: 1e6, k: 1e3, m: 1e-3, mil: 25.4e-6,
    u: 1e-6, "\u00b5": 1e-6, "\u03bc": 1e-6, n: 1e-9, p: 1e-12, f: 1e-15, a: 1e-18
  };

  /** Parse "4.7k", "100nF", "1MEG", "2R2", "4k7", "10 mA" → number. */
  function parseValue(text) {
    if (typeof text === "number") return text;
    if (text === null || text === undefined) throw new Error("empty value");
    var s = String(text).trim().replace(/\s+/g, "").replace(/,/g, ".");
    if (!s) throw new Error("empty value");
    // R-notation: 4k7, 2R2, 1M5 (but not plain exponent numbers)
    var rn = /^([0-9]+)([rRkKmMuUnNpP\u00b5])([0-9]+)([a-zA-Z\u03a9]*)$/.exec(s);
    if (rn && !/^[eE]/.test(rn[2])) {
      var mult = rn[2].toLowerCase() === "r" ? 1 :
        (rn[2] === "M" ? 1e6 : SCALE[rn[2].toLowerCase()] || 1);
      return parseFloat(rn[1] + "." + rn[3]) * mult;
    }
    var m = /^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(.*)$/.exec(s);
    if (!m) throw new Error("cannot read value: " + text);
    var v = parseFloat(m[1]);
    var rest = m[2];
    if (!rest) return v;
    var low = rest.toLowerCase();
    if (low.indexOf("meg") === 0) return v * 1e6;
    if (low.indexOf("mil") === 0) return v * SCALE.mil;
    var c = rest.charAt(0);
    // Engineering style: capital M is mega when followed by nothing or a unit
    // other than "m" (e.g. "1M", "2.2MΩ"); SPICE decks are handled server-side.
    if (c === "M") return v * 1e6;
    if (c === "m") return v * 1e-3;
    var sc = SCALE[c.toLowerCase()];
    if (sc !== undefined && c.toLowerCase() !== "m") return v * sc;
    return v; // bare unit such as "V", "A", "Hz", "Ω"
  }

  var PREFIXES = [
    [1e12, "T"], [1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""],
    [1e-3, "m"], [1e-6, "\u00b5"], [1e-9, "n"], [1e-12, "p"], [1e-15, "f"]
  ];

  /** Format 0.0047 → "4.7 m" + unit. */
  function formatValue(x, unit, digits) {
    unit = unit || "";
    if (digits === undefined) digits = 3;
    if (!isFinite(x)) return (x > 0 ? "∞ " : x < 0 ? "-∞ " : "NaN ") + unit;
    if (x === 0) return "0 " + unit;
    var ax = Math.abs(x);
    for (var i = 0; i < PREFIXES.length; i++) {
      if (ax >= PREFIXES[i][0] * 0.9995) {
        var n = x / PREFIXES[i][0];
        var str = Number(n.toPrecision(digits)).toString();
        return str + " " + PREFIXES[i][1] + unit;
      }
    }
    return Number(x.toPrecision(digits)).toString() + " " + unit;
  }

  // ------------------------------------------------------------------
  // Dense LU decomposition with partial pivoting (Doolittle, in place)
  // ------------------------------------------------------------------
  function luFactor(a, n, perm) {
    for (var i = 0; i < n; i++) perm[i] = i;
    for (var k = 0; k < n; k++) {
      // pivot search
      var p = k, max = Math.abs(a[k][k]);
      for (var r = k + 1; r < n; r++) {
        var v = Math.abs(a[r][k]);
        if (v > max) { max = v; p = r; }
      }
      if (max === 0 || !isFinite(max)) return false;
      if (p !== k) {
        var tmp = a[p]; a[p] = a[k]; a[k] = tmp;
        var tp = perm[p]; perm[p] = perm[k]; perm[k] = tp;
      }
      var rowk = a[k], piv = rowk[k];
      for (var i2 = k + 1; i2 < n; i2++) {
        var rowi = a[i2];
        var f = rowi[k];
        if (f === 0) continue;
        f /= piv;
        rowi[k] = f;
        for (var j = k + 1; j < n; j++) rowi[j] -= f * rowk[j];
      }
    }
    return true;
  }

  function luSolve(a, n, perm, b, out) {
    var x = out || new Float64Array(n);
    for (var i = 0; i < n; i++) x[i] = b[perm[i]];
    for (i = 1; i < n; i++) {
      var row = a[i], s = x[i];
      for (var j = 0; j < i; j++) s -= row[j] * x[j];
      x[i] = s;
    }
    for (i = n - 1; i >= 0; i--) {
      var row2 = a[i], s2 = x[i];
      for (var j2 = i + 1; j2 < n; j2++) s2 -= row2[j2] * x[j2];
      x[i] = s2 / row2[i];
    }
    return x;
  }

  function newMatrix(n) {
    var m = new Array(n);
    for (var i = 0; i < n; i++) m[i] = new Float64Array(n);
    return m;
  }

  // ------------------------------------------------------------------
  // Junction limiting (SPICE3 pnjlim) and FET step limiting
  // ------------------------------------------------------------------
  /**
   * Limit a p-n junction voltage update so exp() stays tame.
   * vnew/vold: proposed/previous junction voltage; vt: n*Vt; vcrit.
   * Returns {v, limited}.
   */
  function pnjlim(vnew, vold, vt, vcrit) {
    if (vnew > vcrit && Math.abs(vnew - vold) > 2 * vt) {
      if (vold > 0) {
        var arg = 1 + (vnew - vold) / vt;
        vnew = arg > 0 ? vold + vt * Math.log(arg) : vcrit;
      } else {
        vnew = vt * Math.log(vnew / vt);
      }
      return [vnew, true];
    }
    return [vnew, false];
  }

  /** Limit FET gate/drain voltage steps (simplified SPICE fetlim). */
  function fetlim(vnew, vold, vto) {
    var vtsthi = Math.abs(2 * (vold - vto)) + 2;
    var vtstlo = vtsthi / 2 + 2;
    var vtox = vto + 3.5;
    var delv = vnew - vold;
    if (vold >= vto) {
      if (vold >= vtox) {
        if (delv <= 0) {
          if (vnew >= vtox) { if (-delv > vtstlo) vnew = vold - vtstlo; }
          else vnew = Math.max(vnew, vto + 2);
        } else if (delv >= vtsthi) vnew = vold + vtsthi;
      } else {
        if (delv <= 0) vnew = Math.max(vnew, vto - 0.5);
        else vnew = Math.min(vnew, vto + 4);
      }
    } else {
      if (delv <= 0) { if (-delv > vtsthi) vnew = vold - vtsthi; }
      else {
        var vtemp = vto + 0.5;
        if (vnew <= vtemp) { if (delv > vtstlo) vnew = vold + vtstlo; }
        else vnew = vtemp;
      }
    }
    return vnew;
  }

  // ------------------------------------------------------------------
  // Union-find for node assignment
  // ------------------------------------------------------------------
  function UnionFind() { this.parent = {}; }
  UnionFind.prototype.find = function (k) {
    var p = this.parent;
    if (p[k] === undefined) { p[k] = k; return k; }
    var r = k;
    while (p[r] !== r) r = p[r];
    while (p[k] !== r) { var nx = p[k]; p[k] = r; k = nx; }
    return r;
  };
  UnionFind.prototype.union = function (a, b) {
    var ra = this.find(a), rb = this.find(b);
    if (ra !== rb) this.parent[rb] = ra;
  };

  function key(x, y) { return x + "," + y; }

  // ------------------------------------------------------------------
  // Simulator
  // ------------------------------------------------------------------
  function Simulator() {
    this.elements = [];
    this.t = 0;
    this.maxTimeStep = 5e-6;
    this.timeStep = 5e-6;
    this.minTimeStep = 5e-14;
    this.method = "trap";           // "trap" | "euler"
    this.maxSubIterations = 200;
    this.gminBase = 1e-12;
    this.gmin = 1e-12;
    this.error = null;              // {message, element}
    this.warnings = [];
    this.analyzed = false;
    this.stepCount = 0;
    this.listeners = [];
    this.logicHigh = 5;             // default logic family
    this.logicThreshold = 2.5;
  }

  Simulator.prototype.setElements = function (list) {
    this.elements = list;
    this.invalidate();
  };
  Simulator.prototype.add = function (e) { this.elements.push(e); this.invalidate(); return e; };
  Simulator.prototype.remove = function (e) {
    var i = this.elements.indexOf(e);
    if (i >= 0) this.elements.splice(i, 1);
    this.invalidate();
  };
  /** Topology or element parameters changed: rebuild before next step. */
  Simulator.prototype.invalidate = function () { this.analyzed = false; };
  /** Only stamped values changed (e.g. a potentiometer moved). */
  Simulator.prototype.restamp = function () { this.needsStamp = true; };

  Simulator.prototype.reset = function () {
    this.t = 0;
    this.stepCount = 0;
    this.timeStep = this.maxTimeStep;
    this.error = null;
    this.nodeVoltages = null;
    for (var i = 0; i < this.elements.length; i++) {
      var e = this.elements[i];
      if (e.reset) e.reset();
    }
    this.analyzed = false;
  };

  /**
   * Build nodes, allocate matrix rows, stamp.  Returns false and sets
   * this.error when the circuit can't be simulated.
   */
  Simulator.prototype.analyze = function () {
    var els = this.elements, i, j, e;
    this.error = null;
    this.warnings = [];
    this.analyzed = true;
    var uf = new UnionFind();
    var postKeys = [];   // per element, array of post keys
    var labelFirst = {};

    // 1) collect posts and merge wire-like connections
    for (i = 0; i < els.length; i++) {
      e = els[i];
      var posts = e.getPosts();
      var keys = [];
      for (j = 0; j < posts.length; j++) {
        var k = key(posts[j].x, posts[j].y);
        uf.find(k);
        keys.push(k);
      }
      postKeys.push(keys);
      var pairs = e.getWirePairs ? e.getWirePairs() : null;
      if (pairs) for (var pi = 0; pi < pairs.length; pi++) uf.union(keys[pairs[pi][0]], keys[pairs[pi][1]]);
      if (e.labelName) {
        var nm = "label:" + e.labelName();
        if (labelFirst[nm] === undefined) labelFirst[nm] = keys[0];
        else uf.union(labelFirst[nm], keys[0]);
      }
    }
    // ground: every ground post merges into one class
    var groundKey = null;
    for (i = 0; i < els.length; i++) {
      if (els[i].isGround && els[i].isGround()) {
        if (groundKey === null) groundKey = postKeys[i][0];
        else uf.union(groundKey, postKeys[i][0]);
      }
    }
    if (groundKey === null) {
      // No ground symbol: use the negative post of the first source, or
      // failing that, the first post of the first element.
      for (i = 0; i < els.length && groundKey === null; i++) {
        if (els[i].defaultGroundPost !== undefined && postKeys[i].length) {
          groundKey = postKeys[i][els[i].defaultGroundPost];
        }
      }
      // Otherwise node 0 is an implicit reference that no post touches:
      // rails, logic inputs and chip outputs are all measured against it.
      if (groundKey === null) {
        groundKey = "__implicit_ground__";
        uf.find(groundKey);
      }
    }

    // 2) number the node classes: ground = 0
    var classIndex = {};
    var groundRoot = uf.find(groundKey);
    classIndex[groundRoot] = 0;
    var nodeCount = 1;
    this.nodePositions = [[]];
    var postCountAt = {};
    for (i = 0; i < els.length; i++) {
      e = els[i];
      var ks = postKeys[i];
      e.nodes = new Array(ks.length + e.getInternalNodeCount());
      for (j = 0; j < ks.length; j++) {
        var rt = uf.find(ks[j]);
        if (classIndex[rt] === undefined) {
          classIndex[rt] = nodeCount++;
          this.nodePositions.push([]);
        }
        e.nodes[j] = classIndex[rt];
        postCountAt[ks[j]] = (postCountAt[ks[j]] || 0) + 1;
      }
      for (j = ks.length; j < e.nodes.length; j++) {
        e.nodes[j] = nodeCount++;
        this.nodePositions.push(null);
      }
    }
    this.postCountAt = postCountAt;
    this.nodeCount = nodeCount;

    // 3) voltage sources
    var vsCount = 0, nonLinear = false;
    this.voltageSources = [];
    for (i = 0; i < els.length; i++) {
      e = els[i];
      var n = e.getVoltageSourceCount();
      e.vs = new Array(n);
      for (j = 0; j < n; j++) { e.vs[j] = vsCount++; this.voltageSources.push([e, j]); }
      if (e.isNonLinear()) nonLinear = true;
      e.volts = e.volts && e.volts.length === e.nodes.length ? e.volts : new Float64Array(e.nodes.length);
    }
    this.vsCount = vsCount;
    this.nonLinear = nonLinear;
    this.matrixSize = nodeCount - 1 + vsCount;

    // 4) sanity checks: loops of voltage sources / shorted sources are caught
    //    as singular matrices; floating sub-circuits get a weak path to ground.
    this._findFloating();

    // 5) wire bookkeeping for current display
    this._buildWireInfo(postKeys);

    this.nodeVoltages = this.nodeVoltages && this.nodeVoltages.length === nodeCount ?
      this.nodeVoltages : new Float64Array(nodeCount);
    this.lastNodeVoltages = new Float64Array(nodeCount);
    this.lastNodeVoltages.set(this.nodeVoltages);
    this.vsCurrents = new Float64Array(vsCount);
    this.timeStep = this.maxTimeStep;
    this.ready = this.stamp();
    return this.ready;
  };

  /** Mark nodes with no conductive path to ground so they get a weak tie. */
  Simulator.prototype._findFloating = function () {
    var n = this.nodeCount, adj = new Array(n), i, j, k;
    for (i = 0; i < n; i++) adj[i] = [];
    for (i = 0; i < this.elements.length; i++) {
      var e = this.elements[i];
      var nodes = e.nodes;
      // Everything except an ideal capacitor conducts at DC; we still link
      // through capacitors here because transient companions conduct.
      for (j = 0; j < nodes.length; j++)
        for (k = j + 1; k < nodes.length; k++)
          if (e.connectsInternally(j, k)) { adj[nodes[j]].push(nodes[k]); adj[nodes[k]].push(nodes[j]); }
      // posts driven against the implicit reference (rails, logic outputs)
      var gp = e.groundedPosts ? e.groundedPosts() : null;
      if (gp) for (j = 0; j < gp.length; j++) { adj[nodes[gp[j]]].push(0); adj[0].push(nodes[gp[j]]); }
    }
    var seen = new Uint8Array(n), stack = [0];
    seen[0] = 1;
    while (stack.length) {
      var u = stack.pop();
      for (j = 0; j < adj[u].length; j++) if (!seen[adj[u][j]]) { seen[adj[u][j]] = 1; stack.push(adj[u][j]); }
    }
    this.floating = [];
    for (i = 1; i < n; i++) if (!seen[i]) this.floating.push(i);
    if (this.floating.length) this.warnings.push("Some parts are not connected to ground; they were tied to ground through 1 GΩ.");
  };

  Simulator.prototype._buildWireInfo = function (postKeys) {
    // Every wire-like connection (wires, closed switches) is an edge between
    // two post points.  Edges are grouped by node; per node a BFS spanning
    // forest lets us recover edge currents from KCL afterwards.
    var els = this.elements, i, j;
    var edgesByNode = {};
    var inEdge = {};             // "elementIndex:post" -> true if part of an edge
    for (i = 0; i < els.length; i++) {
      var e = els[i];
      var pairs = e.getWirePairs ? e.getWirePairs() : null;
      e.pairCurrents = pairs ? new Float64Array(pairs.length) : null;
      if (!pairs) continue;
      for (j = 0; j < pairs.length; j++) {
        var a = postKeys[i][pairs[j][0]], b = postKeys[i][pairs[j][1]];
        inEdge[i + ":" + pairs[j][0]] = true; inEdge[i + ":" + pairs[j][1]] = true;
        var nd = e.nodes[pairs[j][0]];
        (edgesByNode[nd] = edgesByNode[nd] || []).push({ e: e, idx: j, a: a, b: b });
      }
    }
    // terminals: point -> [element, post] for posts that are not wire edges
    var terms = {}, sinks = {};
    for (i = 0; i < els.length; i++) {
      var el = els[i];
      for (j = 0; j < postKeys[i].length; j++) {
        if (inEdge[i + ":" + j]) continue;
        var kk = postKeys[i][j];
        if ((el.isGround && el.isGround()) || el.labelName) { sinks[kk] = el; continue; }
        (terms[kk] = terms[kk] || []).push([el, j]);
      }
    }
    this.wireGroups = [];
    for (var nodeId in edgesByNode) {
      var ws = edgesByNode[nodeId];
      var adj = {};
      ws.forEach(function (w, idx) {
        (adj[w.a] = adj[w.a] || []).push([idx, w.b]);
        (adj[w.b] = adj[w.b] || []).push([idx, w.a]);
      });
      // roots: prefer points where a ground symbol or net label sits, because
      // those can sink the residual current of the tree.
      var pts = Object.keys(adj);
      pts.sort(function (p, q) { return (sinks[q] ? 1 : 0) - (sinks[p] ? 1 : 0); });
      var order = [], parentEdge = {}, visited = {};
      for (var s0 = 0; s0 < pts.length; s0++) {
        var start = pts[s0];
        if (visited[start]) continue;
        visited[start] = true;
        var q = [start], qi = 0;
        while (qi < q.length) {
          var p = q[qi++];
          order.push(p);
          for (var t = 0; t < adj[p].length; t++) {
            var ed = adj[p][t];
            if (!visited[ed[1]]) { visited[ed[1]] = true; parentEdge[ed[1]] = [ed[0], p]; q.push(ed[1]); }
          }
        }
      }
      this.wireGroups.push({ edges: ws, order: order, parentEdge: parentEdge, terms: terms });
    }
  };

  /** Recover wire currents from KCL on each wire tree (leaves first). */
  Simulator.prototype.calcWireCurrents = function () {
    for (var g = 0; g < this.wireGroups.length; g++) {
      var G = this.wireGroups[g];
      var inj = {}, i;
      for (i = 0; i < G.order.length; i++) {
        var p = G.order[i], s = 0, tl = G.terms[p];
        if (tl) for (var k = 0; k < tl.length; k++) s += tl[k][0].getPostCurrent(tl[k][1]);
        inj[p] = s; // current flowing from this point into parts
      }
      for (i = 0; i < G.edges.length; i++) G.edges[i].e.pairCurrents[G.edges[i].idx] = 0;
      for (i = G.order.length - 1; i >= 0; i--) {
        var pt = G.order[i], pe = G.parentEdge[pt];
        if (!pe) continue;
        var w = G.edges[pe[0]], flow = inj[pt];
        // edge current is defined from its first post (a) to its second (b)
        w.e.pairCurrents[w.idx] = (w.a === pe[1]) ? flow : -flow;
        inj[pe[1]] += flow;
      }
      for (i = 0; i < G.edges.length; i++) {
        var ee = G.edges[i].e;
        if (ee.onPairCurrents) ee.onPairCurrents();
      }
    }
  };

  // --- stamping primitives ------------------------------------------
  Simulator.prototype._row = function (node) { return node - 1; };
  Simulator.prototype.stampMatrix = function (i, j, x) {
    if (i > 0 && j > 0) this.A[i - 1][j - 1] += x;
  };
  Simulator.prototype.stampRightSide = function (i, x) {
    if (i > 0) this.b[i - 1] += x;
  };
  Simulator.prototype.vsRow = function (vs) { return this.nodeCount - 1 + vs; };
  Simulator.prototype.stampConductance = function (n1, n2, g) {
    this.stampMatrix(n1, n1, g); this.stampMatrix(n2, n2, g);
    this.stampMatrix(n1, n2, -g); this.stampMatrix(n2, n1, -g);
  };
  Simulator.prototype.stampResistor = function (n1, n2, r) {
    if (!(r > 1e-12)) r = 1e-12;
    this.stampConductance(n1, n2, 1 / r);
  };
  /** Current source of value i flowing from n1 through the source to n2. */
  Simulator.prototype.stampCurrentSource = function (n1, n2, i) {
    this.stampRightSide(n1, -i); this.stampRightSide(n2, i);
  };
  /** Voltage source V(n1)-V(n2)=v; its current flows n1 -> n2 inside source. */
  Simulator.prototype.stampVoltageSource = function (n1, n2, vs, v) {
    var r = this.vsRow(vs);
    if (n1 > 0) { this.A[n1 - 1][r] -= 1; this.A[r][n1 - 1] -= 1; }
    if (n2 > 0) { this.A[n2 - 1][r] += 1; this.A[r][n2 - 1] += 1; }
    // Sign convention: row r reads -V(n1)+V(n2) = -v, i.e. V(n1)-V(n2) = v.
    this.b[r] += -(v || 0);
  };
  Simulator.prototype.updateVoltageSource = function (vs, v) {
    this.b[this.vsRow(vs)] = -v;
  };
  /** VCCS: current g*(V(vp)-V(vn)) flows from cp through the source to cn. */
  Simulator.prototype.stampVCCS = function (cp, cn, vp, vn, g) {
    this.stampMatrix(cp, vp, g); this.stampMatrix(cp, vn, -g);
    this.stampMatrix(cn, vp, -g); this.stampMatrix(cn, vn, g);
  };
  /** VCVS: V(op)-V(on) = gain*(V(ip)-V(in)), using voltage source vs. */
  Simulator.prototype.stampVCVS = function (op, on, ip, inn, gain, vs) {
    this.stampVoltageSource(op, on, vs, 0);
    var r = this.vsRow(vs);
    if (ip > 0) this.A[r][ip - 1] += gain;
    if (inn > 0) this.A[r][inn - 1] -= gain;
  };
  /** CCCS: current gain*I(vs) flows from n1 through the source to n2. */
  Simulator.prototype.stampCCCS = function (n1, n2, vs, gain) {
    var c = this.vsRow(vs);
    // I(vs), the current flowing n1->n2 inside source "vs", is -x[c] with
    // our sign convention.  The CCCS draws gain*I(vs) out of n1.
    if (n1 > 0) this.A[n1 - 1][c] -= gain;
    if (n2 > 0) this.A[n2 - 1][c] += gain;
  };

  /**
   * Stamp a linearised multi-terminal device.
   * nodes[k]: node of terminal k; I[k]: current flowing from the node INTO
   * the device at terminal k for voltages V; J[k][m] = dI[k]/dV[m].
   */
  Simulator.prototype.stampDevice = function (nodes, I, J, V) {
    var n = nodes.length;
    for (var k = 0; k < n; k++) {
      var nk = nodes[k];
      if (nk <= 0) continue;
      var rhs = -I[k];
      for (var m = 0; m < n; m++) {
        var g = J[k][m];
        if (g === 0) continue;
        this.stampMatrix(nk, nodes[m], g);
        rhs += g * V[m];
      }
      this.b[nk - 1] += rhs;
    }
  };

  Simulator.prototype.stamp = function () {
    var size = this.matrixSize;
    this.needsStamp = false;
    this.A = newMatrix(size);
    this.b = new Float64Array(size);
    var els = this.elements;
    for (var i = 0; i < els.length; i++) els[i].stamp(this);
    // weak tie for floating nodes, and gmin on every node for robustness
    for (i = 0; i < this.floating.length; i++) this.stampConductance(this.floating[i], 0, 1e-9);
    for (i = 1; i < this.nodeCount; i++) this.stampMatrix(i, i, this.gminBase);
    this.origA = newMatrix(size);
    for (i = 0; i < size; i++) this.origA[i].set(this.A[i]);
    this.origB = new Float64Array(this.b);
    this.perm = new Int32Array(size);
    this.x = new Float64Array(size);
    if (!this.nonLinear && size > 0) {
      if (!luFactor(this.A, size, this.perm)) {
        return this._fail(this._singularMessage());
      }
    }
    return true;
  };

  Simulator.prototype._singularMessage = function () {
    // Common causes, in plain words.
    return "The circuit can't be solved. Look for a loop of voltage sources or " +
      "wires, a source shorted by a wire, or an inductor across a voltage source.";
  };

  Simulator.prototype._fail = function (msg, el) {
    this.error = { message: msg, element: el || null };
    this.ready = false;
    return false;
  };

  /** Advance one accepted time step.  Returns false on a fatal error. */
  Simulator.prototype.step = function () {
    if (!this.analyzed) { if (!this.analyze()) return false; }
    if (this.needsStamp) { if (!this.stamp()) return false; }
    if (!this.ready || this.matrixSize === 0) return false;
    var els = this.elements, n = els.length, i, size = this.matrixSize;

    for (;;) {
      for (i = 0; i < n; i++) els[i].startIteration(this);
      var maxSub = this.nonLinear ? this.maxSubIterations : 1;
      var ok = false;
      for (var sub = 0; sub < maxSub; sub++) {
        this.subIterations = sub;
        this.converged = true;
        // gmin stepping: as iterations pile up, junctions get a bigger
        // shunt conductance so Newton can find its way.
        this.gmin = sub > 60 ? Math.min(0.1, Math.exp(-9 * Math.LN10 * (1 - (sub - 60) / (maxSub)))) : this.gminBase;
        this.b.set(this.origB);
        if (this.nonLinear) for (i = 0; i < size; i++) this.A[i].set(this.origA[i]);
        for (i = 0; i < n; i++) els[i].doStep(this);
        if (this.nonLinear) {
          if (this.converged && sub > 0) { ok = true; break; }
          if (!luFactor(this.A, size, this.perm)) {
            this.converged = false;
            ok = false;
            break;
          }
        }
        luSolve(this.A, size, this.perm, this.b, this.x);
        var bad = false;
        for (i = 0; i < size; i++) if (!isFinite(this.x[i])) { bad = true; break; }
        if (bad) { this.converged = false; break; }
        this._applySolution(this.x);
        if (!this.nonLinear) { ok = true; break; }
      }
      if (ok) break;
      // Newton failed: halve the step and retry from the last good state.
      this.timeStep /= 2;
      this.goodSteps = 0;
      this.nodeVoltages.set(this.lastNodeVoltages);
      this._pushVoltages();
      if (this.timeStep < this.minTimeStep) {
        this.timeStep = this.maxTimeStep;
        return this._fail("The simulation could not converge at t = " +
          formatValue(this.t, "s") + ". Check for unrealistic part values.");
      }
      if (!this.stamp()) return false;
    }
    this.t += this.timeStep;
    this.stepCount++;
    for (i = 0; i < n; i++) els[i].stepFinished(this);
    this.lastNodeVoltages.set(this.nodeVoltages);
    // grow the step back once things are easy again
    if (this.timeStep < this.maxTimeStep) {
      this.goodSteps = (this.goodSteps || 0) + 1;
      if (this.goodSteps >= 3 && this.subIterations < 5) {
        this.timeStep = Math.min(this.maxTimeStep, this.timeStep * 2);
        this.goodSteps = 0;
        this.stamp();
      }
    }
    for (i = 0; i < this.listeners.length; i++) this.listeners[i](this);
    return true;
  };

  Simulator.prototype._applySolution = function (x) {
    var nc = this.nodeCount;
    this.nodeVoltages[0] = 0;
    for (var i = 1; i < nc; i++) this.nodeVoltages[i] = x[i - 1];
    for (var v = 0; v < this.vsCount; v++) {
      var cur = -x[nc - 1 + v];
      this.vsCurrents[v] = cur;
      var pair = this.voltageSources[v];
      pair[0].setCurrent(pair[1], cur);
    }
    this._pushVoltages();
  };

  Simulator.prototype._pushVoltages = function () {
    var els = this.elements, nv = this.nodeVoltages;
    for (var i = 0; i < els.length; i++) {
      var e = els[i], nodes = e.nodes, vv = e.volts;
      for (var j = 0; j < nodes.length; j++) vv[j] = nv[nodes[j]];
      e.calculateCurrent(this);
    }
  };

  /** Run until simulated time advances by `dt` (or a step budget runs out). */
  Simulator.prototype.runFor = function (dt, maxSteps) {
    var target = this.t + dt, steps = 0;
    maxSteps = maxSteps || 1e7;
    while (this.t < target - 1e-15 && steps < maxSteps) {
      if (!this.step()) return false;
      steps++;
    }
    return true;
  };

  /** Run `seconds` of wall time worth of steps; returns steps done. */
  Simulator.prototype.runWall = function (simSeconds, wallBudgetMs) {
    var start = Date.now(), target = this.t + simSeconds, steps = 0;
    while (this.t < target - 1e-15) {
      if (!this.step()) break;
      steps++;
      if ((steps & 15) === 0 && Date.now() - start > wallBudgetMs) break;
    }
    this.calcWireCurrents();
    return steps;
  };

  /** Voltage of a node index. */
  Simulator.prototype.nodeVoltage = function (n) { return this.nodeVoltages ? this.nodeVoltages[n] : 0; };

  // ------------------------------------------------------------------
  // Exports
  // ------------------------------------------------------------------
  CF.parseValue = parseValue;
  CF.formatValue = formatValue;
  CF.luFactor = luFactor;
  CF.luSolve = luSolve;
  CF.pnjlim = pnjlim;
  CF.fetlim = fetlim;
  CF.Simulator = Simulator;
  CF.VT = 0.025852;  // thermal voltage at 300 K

  if (typeof module !== "undefined" && module.exports) module.exports = CF;
})(typeof globalThis !== "undefined" ? globalThis : this);
