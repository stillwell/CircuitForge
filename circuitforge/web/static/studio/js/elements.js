/*
 * CircuitForge Studio — component library.
 *
 * Copyright (C) 2026 Robert Andrew Stillwell / Enlightec Ltd.
 * GPL-3.0-or-later.  See LICENSE and THIRD_PARTY_NOTICES.md.
 *
 * Every part is defined by two grid points (x1,y1)-(x2,y2), as in CircuitJS1,
 * which makes wiring natural: a two-terminal part has its posts at those
 * points, and multi-terminal parts place their extra posts relative to the
 * line between them.  Chips use (x1,y1) as their top-left pin.
 *
 * Element life cycle (called by engine.js):
 *   stamp(sim)          constant matrix entries
 *   startIteration(sim) once per time step, before Newton
 *   doStep(sim)         every Newton iteration (time-varying / nonlinear)
 *   calculateCurrent()  after every solve
 *   stepFinished(sim)   once the step is accepted (commit state)
 */
(function (root) {
  "use strict";
  var CF = root.CircuitForge = root.CircuitForge || {};
  var VT = 0.025852;
  var fmt = function (x, u) { return CF.formatValue(x, u); };

  var registry = {};
  var order = [];

  // ------------------------------------------------------------------
  // Base element
  // ------------------------------------------------------------------
  function Element(x1, y1, x2, y2, props) {
    this.x1 = x1; this.y1 = y1;
    this.x2 = (x2 === undefined) ? x1 + 64 : x2;
    this.y2 = (y2 === undefined) ? y1 : y2;
    this.props = {};
    var defs = this.fields || [];
    for (var i = 0; i < defs.length; i++) this.props[defs[i].key] = defs[i].def;
    if (props) for (var k in props) if (Object.prototype.hasOwnProperty.call(props, k)) this.props[k] = props[k];
    this.current = 0;
    this.curcount = 0;
    this.nodes = [];
    this.volts = new Float64Array(0);
    this.vs = [];
    this.id = "";
    this.setup();
  }
  Element.prototype.fields = [];
  Element.prototype.postCount = 2;
  Element.prototype.bodyLen = 32;
  Element.prototype.setup = function () {};
  Element.prototype.getInternalNodeCount = function () { return 0; };
  Element.prototype.getVoltageSourceCount = function () { return 0; };
  Element.prototype.isNonLinear = function () { return false; };
  Element.prototype.connectsInternally = function () { return true; };
  Element.prototype.stamp = function () {};
  Element.prototype.startIteration = function () {};
  Element.prototype.doStep = function () {};
  Element.prototype.stepFinished = function () {};
  Element.prototype.calculateCurrent = function () {};
  Element.prototype.setCurrent = function (j, c) { this.current = c; };
  Element.prototype.reset = function () { this.current = 0; this.curcount = 0; if (this.volts) this.volts.fill(0); };
  /** Current flowing from the node into this part at post k. */
  Element.prototype.getPostCurrent = function (k) {
    if (this.postCount === 2) return k === 0 ? this.current : -this.current;
    return 0;
  };
  Element.prototype.getPosts = function () {
    return [{ x: this.x1, y: this.y1 }, { x: this.x2, y: this.y2 }];
  };
  Element.prototype.voltDiff = function () { return this.volts[0] - this.volts[1]; };
  Element.prototype.prop = function (k) { return this.props[k]; };
  Element.prototype.num = function (k) {
    var v = this.props[k];
    if (typeof v === "number") return v;
    try { return CF.parseValue(v); } catch (e) { return 0; }
  };
  Element.prototype.serialize = function () {
    return { type: this.type, id: this.id, x1: this.x1, y1: this.y1, x2: this.x2, y2: this.y2,
             p: JSON.parse(JSON.stringify(this.props)) };
  };
  // geometry helpers
  Element.prototype.geom = function () {
    var dx = this.x2 - this.x1, dy = this.y2 - this.y1;
    var len = Math.sqrt(dx * dx + dy * dy) || 1;
    return { dx: dx, dy: dy, len: len, ux: dx / len, uy: dy / len, px: -dy / len, py: dx / len };
  };
  /** Point at fraction f along the line, offset g perpendicular. */
  Element.prototype.at = function (f, g) {
    var G = this.geom();
    g = g || 0;
    return { x: this.x1 + G.dx * f + G.px * g, y: this.y1 + G.dy * f + G.py * g };
  };
  /** Point at distance d along the line from p1, offset g perpendicular. */
  Element.prototype.atd = function (d, g) {
    var G = this.geom();
    g = g || 0;
    return { x: this.x1 + G.ux * d + G.px * g, y: this.y1 + G.uy * d + G.py * g };
  };
  Element.prototype.bodyRange = function () {
    var G = this.geom(), bl = Math.min(this.bodyLen, G.len);
    return [(G.len - bl) / 2, (G.len + bl) / 2];
  };
  /** Hit test: distance from point to the part (world units). */
  Element.prototype.distanceTo = function (x, y) {
    var posts = this.getPosts();
    if (posts.length === 1) {
      var q = this.getBox();
      if (x >= q.x1 && x <= q.x2 && y >= q.y1 && y <= q.y2) return 0;
      return Math.hypot(x - posts[0].x, y - posts[0].y);
    }
    return segDist(x, y, this.x1, this.y1, this.x2, this.y2);
  };
  Element.prototype.getBox = function () {
    var posts = this.getPosts();
    var xs = [this.x1, this.x2], ys = [this.y1, this.y2];
    for (var i = 0; i < posts.length; i++) { xs.push(posts[i].x); ys.push(posts[i].y); }
    var pad = 12;
    return { x1: Math.min.apply(null, xs) - pad, y1: Math.min.apply(null, ys) - pad,
             x2: Math.max.apply(null, xs) + pad, y2: Math.max.apply(null, ys) + pad };
  };
  Element.prototype.move = function (dx, dy) { this.x1 += dx; this.y1 += dy; this.x2 += dx; this.y2 += dy; };
  /** Rotate 90° clockwise about the first point. */
  Element.prototype.rotate = function () {
    var dx = this.x2 - this.x1, dy = this.y2 - this.y1;
    this.x2 = this.x1 - dy; this.y2 = this.y1 + dx;
  };
  Element.prototype.flip = function () {
    var x = this.x1, y = this.y1; this.x1 = this.x2; this.y1 = this.y2; this.x2 = x; this.y2 = y;
  };
  Element.prototype.getInfo = function () {
    return [this.title + (this.id ? " " + this.id : "")];
  };
  Element.prototype.valueText = function () { return ""; };
  Element.prototype.draw = function (R) { R.lead(this.x1, this.y1, this.x2, this.y2, this.volts[0] || 0, this.volts[1] || 0); };
  /** Draw the two leads of a two-terminal part and return body endpoints. */
  Element.prototype.drawLeads = function (R) {
    var br = this.bodyRange();
    var a = this.atd(br[0]), b = this.atd(br[1]);
    R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
    R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
    return [a, b];
  };
  Element.prototype.drawDots = function (R) {
    if (this.postCount === 2) R.dots(this.x1, this.y1, this.x2, this.y2, this.curcount);
  };
  Element.prototype.drawValue = function (R, text, off) {
    if (!text) return;
    off = off === undefined ? -18 : off;
    var G = this.geom();
    if (Math.abs(G.dy) > Math.abs(G.dx)) {
      // upright part: put the text beside it, aligned away from the body,
      // so a wide label never runs across the symbol
      var side = (G.px * off) >= 0 ? 1 : -1, d = Math.max(10, Math.abs(off) - 4);
      var m = this.at(0.5, 0);
      R.label(text, m.x + side * d, m.y, side > 0 ? "left" : "right");
      return;
    }
    var p = this.at(0.5, off);
    R.label(text, p.x, p.y);
  };
  Element.prototype.basicInfo = function (arr) {
    arr.push("I = " + fmt(Math.abs(this.current), "A"));
    arr.push("Vd = " + fmt(this.voltDiff(), "V"));
    return arr;
  };
  Element.prototype.power = function () { return this.voltDiff() * this.current; };

  function segDist(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1, l2 = dx * dx + dy * dy;
    var t = l2 ? ((px - x1) * dx + (py - y1) * dy) / l2 : 0;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function inherit(Base, spec) {
    var Ctor = function (x1, y1, x2, y2, props) { Base.call(this, x1, y1, x2, y2, props); };
    Ctor.prototype = Object.create(Base.prototype);
    Ctor.prototype.constructor = Ctor;
    for (var k in spec) Ctor.prototype[k] = spec[k];
    return Ctor;
  }

  function define(type, Base, spec) {
    spec.type = type;
    var C = inherit(Base, spec);
    registry[type] = C;
    order.push(type);
    return C;
  }

  // Common field helpers
  function F(key, label, def, unit, extra) {
    var f = { key: key, label: label, def: def, unit: unit || "" };
    if (extra) for (var k in extra) f[k] = extra[k];
    return f;
  }

  // ------------------------------------------------------------------
  // Wires, ground, labels, text
  // ------------------------------------------------------------------
  define("wire", Element, {
    title: "Wire", category: "Basic", prefix: "",
    getWirePairs: function () { return [[0, 1]]; },
    onPairCurrents: function () { this.current = this.pairCurrents[0]; },
    getPostCurrent: function () { return 0; },
    draw: function (R) { R.lead(this.x1, this.y1, this.x2, this.y2, this.volts[0], this.volts[0]); },
    getInfo: function () { return ["Wire", "I = " + fmt(Math.abs(this.current), "A"), "V = " + fmt(this.volts[0], "V")]; }
  });

  define("ground", Element, {
    title: "Ground", category: "Basic", prefix: "", postCount: 1,
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    isGround: function () { return true; },
    getPostCurrent: function () { return 0; },
    rotate: function () { Element.prototype.rotate.call(this); },
    draw: function (R) {
      var G = this.geom(), c = R.ctx;
      // Ground symbol drawn along the direction (x1,y1)->(x2,y2), default down.
      var dir = { x: G.ux, y: G.uy };
      if (this.x2 === this.x1 + 64 && this.y2 === this.y1) dir = { x: 0, y: 1 };
      var p = { x: -dir.y, y: dir.x };
      var bx = this.x1 + dir.x * 12, by = this.y1 + dir.y * 12;
      R.lead(this.x1, this.y1, bx, by, 0, 0);
      c.strokeStyle = R.color(0);
      c.lineWidth = 2;
      c.beginPath();
      for (var i = 0; i < 3; i++) {
        var w = 10 - i * 3.5, o = i * 4;
        c.moveTo(bx + dir.x * o - p.x * w, by + dir.y * o - p.y * w);
        c.lineTo(bx + dir.x * o + p.x * w, by + dir.y * o + p.y * w);
      }
      c.stroke();
    },
    getBox: function () { return { x1: this.x1 - 12, y1: this.y1 - 4, x2: this.x1 + 12, y2: this.y1 + 24 }; },
    getInfo: function () { return ["Ground", "0 V reference"]; }
  });

  define("label", Element, {
    title: "Net label", category: "Basic", prefix: "", postCount: 1,
    fields: [F("name", "Name", "OUT", "", { type: "text" })],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    labelName: function () { return String(this.props.name || ""); },
    getPostCurrent: function () { return 0; },
    draw: function (R) {
      var c = R.ctx, name = this.labelName();
      R.lead(this.x1, this.y1, this.x1 + 12, this.y1, this.volts[0], this.volts[0]);
      c.font = "bold 12px system-ui, sans-serif";
      var w = c.measureText(name).width + 14;
      c.strokeStyle = R.color(this.volts[0]);
      c.lineWidth = 1.5;
      c.beginPath();
      c.moveTo(this.x1 + 12, this.y1);
      c.lineTo(this.x1 + 20, this.y1 - 9); c.lineTo(this.x1 + 20 + w, this.y1 - 9);
      c.lineTo(this.x1 + 20 + w, this.y1 + 9); c.lineTo(this.x1 + 20, this.y1 + 9);
      c.closePath(); c.stroke();
      c.fillStyle = R.textColor; c.textAlign = "left"; c.textBaseline = "middle";
      c.fillText(name, this.x1 + 26, this.y1 + 1);
    },
    getBox: function () { return { x1: this.x1 - 4, y1: this.y1 - 12, x2: this.x1 + 90, y2: this.y1 + 12 }; },
    getInfo: function () { return ["Net label \u201c" + this.labelName() + "\u201d", "V = " + fmt(this.volts[0], "V")]; }
  });

  define("text", Element, {
    title: "Text", category: "Basic", prefix: "", postCount: 0,
    fields: [F("text", "Text", "Note", "", { type: "text" }), F("size", "Size", 14, "px")],
    getPosts: function () { return []; },
    draw: function (R) {
      var c = R.ctx;
      c.font = (this.num("size") || 14) + "px system-ui, sans-serif";
      c.fillStyle = R.textColor; c.textAlign = "left"; c.textBaseline = "top";
      var lines = String(this.props.text).split("\n");
      for (var i = 0; i < lines.length; i++) c.fillText(lines[i], this.x1, this.y1 + i * (this.num("size") * 1.25));
    },
    getBox: function () {
      var s = this.num("size") || 14, lines = String(this.props.text).split("\n");
      var w = 0; for (var i = 0; i < lines.length; i++) w = Math.max(w, lines[i].length * s * 0.55);
      return { x1: this.x1, y1: this.y1, x2: this.x1 + w, y2: this.y1 + lines.length * s * 1.25 };
    },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () { return ["Text"]; }
  });

  // ------------------------------------------------------------------
  // Passive parts
  // ------------------------------------------------------------------
  var Resistor = define("resistor", Element, {
    title: "Resistor", category: "Passive", prefix: "R",
    fields: [F("resistance", "Resistance", 1000, "\u03a9", { min: 1e-6 })],
    stamp: function (sim) { sim.stampResistor(this.nodes[0], this.nodes[1], Math.max(this.num("resistance"), 1e-6)); },
    calculateCurrent: function () { this.current = this.voltDiff() / Math.max(this.num("resistance"), 1e-6); },
    valueText: function () { return fmt(this.num("resistance"), "\u03a9"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      var n = 6, seg = (this.bodyRange()[1] - this.bodyRange()[0]) / (n * 2);
      c.lineWidth = 2;
      R.gradientStroke(ab[0], ab[1], this.volts[0], this.volts[1]);
      c.beginPath();
      c.moveTo(ab[0].x, ab[0].y);
      if (R.iec) {
        var w = 6;
        c.moveTo(ab[0].x + G.px * w, ab[0].y + G.py * w);
        c.lineTo(ab[1].x + G.px * w, ab[1].y + G.py * w);
        c.lineTo(ab[1].x - G.px * w, ab[1].y - G.py * w);
        c.lineTo(ab[0].x - G.px * w, ab[0].y - G.py * w);
        c.closePath();
      } else {
        for (var i = 0; i < n * 2; i++) {
          var off = (i % 4 === 0 || i % 4 === 3) ? 0 : 0;
          var s = (i % 2 === 0) ? 1 : -1;
          var d = seg * (i + 0.5);
          var x = ab[0].x + G.ux * d + G.px * 6 * s, y = ab[0].y + G.uy * d + G.py * 6 * s;
          c.lineTo(x + off, y);
        }
        c.lineTo(ab[1].x, ab[1].y);
      }
      c.stroke();
      this.drawValue(R, this.valueText());
    },
    getInfo: function () {
      var a = ["Resistor " + this.id, "R = " + this.valueText()];
      this.basicInfo(a); a.push("P = " + fmt(this.power(), "W")); return a;
    }
  });

  var Capacitor = define("capacitor", Element, {
    title: "Capacitor", category: "Passive", prefix: "C", bodyLen: 12,
    fields: [F("capacitance", "Capacitance", 10e-6, "F", { min: 1e-18 }), F("ic", "Initial voltage", 0, "V")],
    setup: function () { this.reset(); },
    reset: function () {
      Element.prototype.reset.call(this);
      this.vPrev = this.num("ic"); this.iPrev = 0; this.curSource = 0;
    },
    stamp: function (sim) {
      var C = Math.max(this.num("capacitance"), 1e-18), dt = sim.timeStep;
      this.geq = sim.method === "euler" ? C / dt : 2 * C / dt;
      sim.stampConductance(this.nodes[0], this.nodes[1], this.geq);
    },
    startIteration: function (sim) {
      this.curSource = sim.method === "euler" ? -this.geq * this.vPrev : -(this.geq * this.vPrev + this.iPrev);
    },
    doStep: function (sim) { sim.stampCurrentSource(this.nodes[0], this.nodes[1], this.curSource); },
    calculateCurrent: function () { if (this.geq !== undefined) this.current = this.geq * this.voltDiff() + this.curSource; },
    stepFinished: function () { this.vPrev = this.voltDiff(); this.iPrev = this.current; },
    valueText: function () { return fmt(this.num("capacitance"), "F"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom(), w = 12;
      c.lineWidth = 3;
      c.strokeStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(ab[0].x - G.px * w, ab[0].y - G.py * w); c.lineTo(ab[0].x + G.px * w, ab[0].y + G.py * w); c.stroke();
      c.strokeStyle = R.color(this.volts[1]);
      c.beginPath();
      if (this.polar) {
        // curved negative plate
        var mx = ab[1].x + G.ux * 4, my = ab[1].y + G.uy * 4;
        c.moveTo(ab[1].x - G.px * w, ab[1].y - G.py * w);
        c.quadraticCurveTo(mx - G.ux * 8, my - G.uy * 8, ab[1].x + G.px * w, ab[1].y + G.py * w);
      } else {
        c.moveTo(ab[1].x - G.px * w, ab[1].y - G.py * w); c.lineTo(ab[1].x + G.px * w, ab[1].y + G.py * w);
      }
      c.stroke();
      if (this.polar) { var pp = this.atd(this.bodyRange()[0] - 8, 10); R.label("+", pp.x, pp.y); }
      this.drawValue(R, this.valueText(), -22);
    },
    getInfo: function () {
      var a = [(this.polar ? "Electrolytic capacitor " : "Capacitor ") + this.id, "C = " + this.valueText()];
      this.basicInfo(a);
      var C = this.num("capacitance"), v = this.voltDiff();
      a.push("Stored energy = " + fmt(0.5 * C * v * v, "J"));
      if (this.polar && v < -0.5) a.push("\u26a0 Reverse biased!");
      return a;
    }
  });

  define("capacitor_polar", Capacitor, { title: "Electrolytic capacitor", polar: true,
    fields: [F("capacitance", "Capacitance", 100e-6, "F", { min: 1e-18 }), F("ic", "Initial voltage", 0, "V")] });

  define("inductor", Element, {
    title: "Inductor", category: "Passive", prefix: "L", bodyLen: 40,
    fields: [F("inductance", "Inductance", 1e-3, "H", { min: 1e-15 }), F("ic", "Initial current", 0, "A")],
    setup: function () { this.reset(); },
    reset: function () { Element.prototype.reset.call(this); this.iPrev = this.num("ic"); this.vPrev = 0; this.current = this.iPrev; },
    stamp: function (sim) {
      var L = Math.max(this.num("inductance"), 1e-15), dt = sim.timeStep;
      this.geq = sim.method === "euler" ? dt / L : dt / (2 * L);
      sim.stampConductance(this.nodes[0], this.nodes[1], this.geq);
    },
    startIteration: function (sim) {
      this.curSource = sim.method === "euler" ? this.iPrev : this.iPrev + this.geq * this.vPrev;
    },
    doStep: function (sim) { sim.stampCurrentSource(this.nodes[0], this.nodes[1], this.curSource); },
    calculateCurrent: function () { if (this.geq !== undefined && this.curSource !== undefined) this.current = this.geq * this.voltDiff() + this.curSource; },
    stepFinished: function () { this.vPrev = this.voltDiff(); this.iPrev = this.current; },
    valueText: function () { return fmt(this.num("inductance"), "H"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      var loops = 4, L = this.bodyRange()[1] - this.bodyRange()[0], r = L / loops / 2;
      c.lineWidth = 2;
      R.gradientStroke(ab[0], ab[1], this.volts[0], this.volts[1]);
      c.beginPath();
      var ang = Math.atan2(G.uy, G.ux);
      for (var i = 0; i < loops; i++) {
        var cx = ab[0].x + G.ux * r * (2 * i + 1), cy = ab[0].y + G.uy * r * (2 * i + 1);
        c.arc(cx, cy, r, ang + Math.PI, ang, false);
      }
      c.stroke();
      this.drawValue(R, this.valueText(), -16);
    },
    getInfo: function () {
      var a = ["Inductor " + this.id, "L = " + this.valueText()];
      this.basicInfo(a);
      var L = this.num("inductance");
      a.push("Stored energy = " + fmt(0.5 * L * this.current * this.current, "J"));
      return a;
    }
  });

  define("potentiometer", Element, {
    title: "Potentiometer", category: "Passive", prefix: "RV", postCount: 3, bodyLen: 48,
    fields: [F("resistance", "Resistance", 10000, "\u03a9", { min: 1e-3 }),
             F("position", "Wiper position", 0.5, "", { min: 0, max: 1, step: 0.01, slider: true })],
    getPosts: function () {
      var w = this.at(0.5, 32);
      return [{ x: this.x1, y: this.y1 }, { x: this.x2, y: this.y2 }, { x: Math.round(w.x), y: Math.round(w.y) }];
    },
    parts: function () {
      var R = Math.max(this.num("resistance"), 1e-3), p = Math.min(1, Math.max(0, this.num("position")));
      return [Math.max(R * p, 1e-3), Math.max(R * (1 - p), 1e-3)];
    },
    stamp: function (sim) {
      var r = this.parts();
      sim.stampResistor(this.nodes[0], this.nodes[2], r[0]);
      sim.stampResistor(this.nodes[2], this.nodes[1], r[1]);
    },
    calculateCurrent: function () {
      var r = this.parts();
      this.i1 = (this.volts[0] - this.volts[2]) / r[0];
      this.i2 = (this.volts[2] - this.volts[1]) / r[1];
      this.current = this.i1;
    },
    getPostCurrent: function (k) { return k === 0 ? this.i1 || 0 : k === 1 ? -(this.i2 || 0) : (this.i2 || 0) - (this.i1 || 0); },
    interactive: true,
    onWheel: function (d) { this.props.position = Math.min(1, Math.max(0, this.num("position") + d * 0.02)); return "restamp"; },
    valueText: function () { return fmt(this.num("resistance"), "\u03a9"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      c.lineWidth = 2;
      R.gradientStroke(ab[0], ab[1], this.volts[0], this.volts[1]);
      c.beginPath(); c.moveTo(ab[0].x, ab[0].y);
      var n = 8, seg = 48 / (n * 2);
      for (var i = 0; i < n * 2; i++) {
        var s = (i % 2 === 0) ? 1 : -1, d = seg * (i + 0.5);
        c.lineTo(ab[0].x + G.ux * d + G.px * 6 * s, ab[0].y + G.uy * d + G.py * 6 * s);
      }
      c.lineTo(ab[1].x, ab[1].y); c.stroke();
      // wiper arrow at its position along the body
      var pos = this.num("position"), wp = this.getPosts()[2];
      var tip = { x: ab[0].x + G.ux * 48 * pos + G.px * 8, y: ab[0].y + G.uy * 48 * pos + G.py * 8 };
      var mid = { x: wp.x - G.px * 12, y: wp.y - G.py * 12 };
      R.lead(wp.x, wp.y, mid.x, mid.y, this.volts[2], this.volts[2]);
      c.strokeStyle = R.color(this.volts[2]); c.lineWidth = 2;
      c.beginPath(); c.moveTo(mid.x, mid.y); c.lineTo(tip.x + G.px * 6, tip.y + G.py * 6); c.lineTo(tip.x, tip.y); c.stroke();
      c.beginPath(); c.moveTo(tip.x, tip.y);
      c.lineTo(tip.x + G.px * 6 + G.ux * 4, tip.y + G.py * 6 + G.uy * 4);
      c.lineTo(tip.x + G.px * 6 - G.ux * 4, tip.y + G.py * 6 - G.uy * 4); c.closePath();
      c.fillStyle = R.color(this.volts[2]); c.fill();
      R.dots(this.x1, this.y1, this.x2, this.y2, this.curcount);
      this.drawValue(R, this.valueText() + " @ " + Math.round(pos * 100) + "%", -18);
    },
    drawDots: function () {},
    getInfo: function () {
      var r = this.parts();
      return ["Potentiometer " + this.id, "R = " + this.valueText(), "Wiper at " + Math.round(this.num("position") * 100) + "%",
              "R(1\u2013W) = " + fmt(r[0], "\u03a9"), "R(W\u20132) = " + fmt(r[1], "\u03a9"), "V(wiper) = " + fmt(this.volts[2], "V"),
              "Scroll the mouse wheel over it to turn it."];
    }
  });

  define("switch", Element, {
    title: "Switch (SPST)", category: "Switches", prefix: "SW",
    fields: [F("closed", "Closed", false, "", { type: "bool" })],
    getWirePairs: function () { return this.props.closed ? [[0, 1]] : []; },
    onPairCurrents: function () { this.current = this.pairCurrents[0]; },
    connectsInternally: function () { return !!this.props.closed; },
    getPostCurrent: function () { return 0; },
    interactive: true,
    onClick: function () { this.props.closed = !this.props.closed; if (!this.props.closed) this.current = 0; return "analyze"; },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      c.lineWidth = 2.5;
      c.strokeStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(ab[0].x, ab[0].y);
      if (this.props.closed) c.lineTo(ab[1].x, ab[1].y);
      else c.lineTo(ab[1].x + G.px * 14 - G.ux * 2, ab[1].y + G.py * 14 - G.uy * 2);
      c.stroke();
      R.dotAt(ab[0].x, ab[0].y); R.dotAt(ab[1].x, ab[1].y);
      if (!this.props.closed) this.current = 0;
      this.drawValue(R, this.props.closed ? "closed" : "open", -20);
    },
    getInfo: function () { return [this.title + " " + this.id, this.props.closed ? "Closed" : "Open", "I = " + fmt(Math.abs(this.current), "A"), "Click to toggle."]; }
  });

  define("pushswitch", registry["switch"], {
    title: "Push button", prefix: "SW",
    fields: [F("closed", "Pressed", false, "", { type: "bool" })],
    momentary: true,
    onPress: function () { this.props.closed = true; return "analyze"; },
    onRelease: function () { this.props.closed = false; this.current = 0; return "analyze"; },
    onClick: null,
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      var off = this.props.closed ? 2 : 10;
      c.lineWidth = 2.5; c.strokeStyle = R.color(this.volts[0]);
      c.beginPath();
      c.moveTo(ab[0].x + G.px * off, ab[0].y + G.py * off); c.lineTo(ab[1].x + G.px * off, ab[1].y + G.py * off);
      var m = this.at(0.5, off);
      c.moveTo(m.x, m.y); c.lineTo(m.x + G.px * 10, m.y + G.py * 10);
      c.stroke();
      R.dotAt(ab[0].x, ab[0].y); R.dotAt(ab[1].x, ab[1].y);
    },
    getInfo: function () { return ["Push button " + this.id, this.props.closed ? "Pressed" : "Released", "Hold the mouse button on it to press."]; }
  });

  define("spdt", Element, {
    title: "Switch (SPDT)", category: "Switches", prefix: "SW", postCount: 3,
    fields: [F("position", "Position (0 = A, 1 = B)", 0, "", { type: "select", options: [[0, "A"], [1, "B"]] })],
    getPosts: function () {
      var b = this.at(1, 32);
      return [{ x: this.x1, y: this.y1 }, { x: this.x2, y: this.y2 }, { x: Math.round(b.x), y: Math.round(b.y) }];
    },
    getWirePairs: function () { return [[0, Number(this.props.position) ? 2 : 1]]; },
    onPairCurrents: function () { this.current = this.pairCurrents[0]; },
    connectsInternally: function (a, b) { var t = Number(this.props.position) ? 2 : 1; return (a === 0 && b === t) || (b === 0 && a === t); },
    getPostCurrent: function () { return 0; },
    interactive: true,
    onClick: function () { this.props.position = Number(this.props.position) ? 0 : 1; return "analyze"; },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), posts = this.getPosts();
      var a = this.atd(this.bodyRange()[0]), b = this.atd(this.bodyRange()[1]);
      var b2 = { x: b.x + G.px * 32, y: b.y + G.py * 32 };
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      R.lead(b2.x, b2.y, posts[2].x, posts[2].y, this.volts[2], this.volts[2]);
      c.lineWidth = 2.5; c.strokeStyle = R.color(this.volts[0]);
      var t = Number(this.props.position) ? b2 : b;
      c.beginPath(); c.moveTo(a.x, a.y); c.lineTo(t.x, t.y); c.stroke();
      R.dotAt(a.x, a.y); R.dotAt(b.x, b.y); R.dotAt(b2.x, b2.y);
      R.dots(this.x1, this.y1, a.x, a.y, this.curcount);
      R.dots(a.x, a.y, t.x, t.y, this.curcount);
      if (Number(this.props.position)) R.dots(b2.x, b2.y, posts[2].x, posts[2].y, this.curcount);
      else R.dots(b.x, b.y, this.x2, this.y2, this.curcount);
    },
    drawDots: function () {},
    getInfo: function () { return ["Switch (SPDT) " + this.id, "Position " + (Number(this.props.position) ? "B" : "A"), "Click to toggle."]; }
  });

  define("lamp", Resistor, {
    title: "Lamp", category: "Outputs", prefix: "LP", bodyLen: 28,
    fields: [F("voltage", "Rated voltage", 12, "V"), F("power", "Rated power", 5, "W")],
    num: Element.prototype.num,
    stamp: function (sim) { sim.stampResistor(this.nodes[0], this.nodes[1], this.res()); },
    res: function () { var v = this.num("voltage"), p = Math.max(this.num("power"), 1e-6); return Math.max(v * v / p, 1e-3); },
    calculateCurrent: function () { this.current = this.voltDiff() / this.res(); },
    valueText: function () { return fmt(this.num("voltage"), "V") + " " + fmt(this.num("power"), "W"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx;
      var m = this.at(0.5), r = 14;
      var bright = Math.min(1, Math.abs(this.power()) / Math.max(this.num("power"), 1e-9));
      if (bright > 0.01) {
        var g = c.createRadialGradient(m.x, m.y, 2, m.x, m.y, r * 2.4);
        g.addColorStop(0, "rgba(255,230,120," + (0.9 * bright) + ")");
        g.addColorStop(1, "rgba(255,200,60,0)");
        c.fillStyle = g; c.beginPath(); c.arc(m.x, m.y, r * 2.4, 0, 7); c.fill();
      }
      c.fillStyle = "rgba(255," + Math.round(200 + 55 * bright) + "," + Math.round(80 + 120 * (1 - bright)) + "," + (0.15 + 0.85 * bright) + ")";
      c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath(); c.arc(m.x, m.y, r, 0, 7); c.fill(); c.stroke();
      c.beginPath();
      c.moveTo(m.x - r * 0.7, m.y - r * 0.7); c.lineTo(m.x + r * 0.7, m.y + r * 0.7);
      c.moveTo(m.x + r * 0.7, m.y - r * 0.7); c.lineTo(m.x - r * 0.7, m.y + r * 0.7);
      c.stroke();
      R.lead(ab[0].x, ab[0].y, m.x - this.geom().ux * r, m.y - this.geom().uy * r, this.volts[0], this.volts[0]);
      R.lead(m.x + this.geom().ux * r, m.y + this.geom().uy * r, ab[1].x, ab[1].y, this.volts[1], this.volts[1]);
      this.drawValue(R, this.valueText(), -26);
    },
    getInfo: function () {
      var a = ["Lamp " + this.id, "Rated " + this.valueText(), "R = " + fmt(this.res(), "\u03a9")];
      this.basicInfo(a); a.push("P = " + fmt(this.power(), "W"));
      a.push("Brightness " + Math.round(100 * Math.min(1, Math.abs(this.power()) / this.num("power"))) + "%");
      return a;
    }
  });

  define("fuse", Resistor, {
    title: "Fuse", category: "Passive", prefix: "F",
    fields: [F("rating", "Current rating", 1, "A"), F("resistance", "Resistance", 0.05, "\u03a9")],
    setup: function () { this.blown = false; this.heat = 0; },
    reset: function () { Element.prototype.reset.call(this); this.blown = false; this.heat = 0; },
    stamp: function (sim) { sim.stampResistor(this.nodes[0], this.nodes[1], this.blown ? 1e9 : Math.max(this.num("resistance"), 1e-6)); },
    calculateCurrent: function () { this.current = this.voltDiff() / (this.blown ? 1e9 : Math.max(this.num("resistance"), 1e-6)); },
    stepFinished: function (sim) {
      // I^2 t heating: blows after about 10 ms at 2x rating
      var r = this.num("rating"), i = this.current;
      this.heat += (i * i - r * r) * sim.timeStep;
      if (this.heat < 0) this.heat = 0;
      if (!this.blown && this.heat > 0.03 * r * r) { this.blown = true; sim.restamp(); }
    },
    valueText: function () { return fmt(this.num("rating"), "A") + (this.blown ? " BLOWN" : ""); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom(), w = 6;
      c.strokeStyle = R.fg; c.lineWidth = 1.5;
      c.beginPath();
      c.moveTo(ab[0].x + G.px * w, ab[0].y + G.py * w); c.lineTo(ab[1].x + G.px * w, ab[1].y + G.py * w);
      c.lineTo(ab[1].x - G.px * w, ab[1].y - G.py * w); c.lineTo(ab[0].x - G.px * w, ab[0].y - G.py * w); c.closePath(); c.stroke();
      c.lineWidth = 2; R.gradientStroke(ab[0], ab[1], this.volts[0], this.volts[1]);
      c.beginPath(); c.moveTo(ab[0].x, ab[0].y);
      if (this.blown) { var m = this.at(0.5); c.lineTo(m.x - G.ux * 4, m.y - G.uy * 4); c.moveTo(m.x + G.ux * 4, m.y + G.uy * 4); }
      c.lineTo(ab[1].x, ab[1].y); c.stroke();
      this.drawValue(R, this.valueText());
    },
    getInfo: function () { var a = ["Fuse " + this.id, "Rating " + fmt(this.num("rating"), "A"), this.blown ? "Blown. Press Reset to replace it." : "Intact"]; this.basicInfo(a); return a; }
  });

  // Coupled inductors (transformer) with a 2x2 companion model.
  define("transformer", Element, {
    title: "Transformer", category: "Passive", prefix: "T", postCount: 4,
    fields: [F("inductance", "Primary inductance", 4, "H"), F("ratio", "Turns ratio (sec/pri)", 0.1, ""),
             F("coupling", "Coupling k", 0.999, "", { min: 0, max: 0.99999 })],
    setup: function () { this.reset(); },
    reset: function () { Element.prototype.reset.call(this); this.i = [0, 0]; this.v = [0, 0]; this.ic = [0, 0]; },
    // posts: p1 top-left (x1,y1), p2 bottom-left, s1 top-right, s2 bottom-right
    getPosts: function () {
      var a = this.at(0, 32), b = this.at(1, 32);
      return [{ x: this.x1, y: this.y1 }, { x: Math.round(a.x), y: Math.round(a.y) },
              { x: this.x2, y: this.y2 }, { x: Math.round(b.x), y: Math.round(b.y) }];
    },
    connectsInternally: function (a, b) { return (a < 2) === (b < 2); },
    gammas: function (dt, method) {
      var L1 = Math.max(this.num("inductance"), 1e-12), n = this.num("ratio") || 1;
      var L2 = L1 * n * n, k = Math.min(0.99999, Math.max(0, this.num("coupling")));
      var M = k * Math.sqrt(L1 * L2), det = L1 * L2 - M * M;
      var f = method === "euler" ? dt : dt / 2;
      return [[f * L2 / det, -f * M / det], [-f * M / det, f * L1 / det]];
    },
    stamp: function (sim) {
      var g = this.g = this.gammas(sim.timeStep, sim.method), N = this.nodes;
      sim.stampVCCS(N[0], N[1], N[0], N[1], g[0][0]);
      sim.stampVCCS(N[0], N[1], N[2], N[3], g[0][1]);
      sim.stampVCCS(N[2], N[3], N[0], N[1], g[1][0]);
      sim.stampVCCS(N[2], N[3], N[2], N[3], g[1][1]);
    },
    startIteration: function (sim) {
      var g = this.g;
      if (sim.method === "euler") this.ic = [this.i[0], this.i[1]];
      else this.ic = [this.i[0] + g[0][0] * this.v[0] + g[0][1] * this.v[1],
                      this.i[1] + g[1][0] * this.v[0] + g[1][1] * this.v[1]];
    },
    doStep: function (sim) {
      sim.stampCurrentSource(this.nodes[0], this.nodes[1], this.ic[0]);
      sim.stampCurrentSource(this.nodes[2], this.nodes[3], this.ic[1]);
    },
    calculateCurrent: function () {
      if (!this.g) return;
      var v1 = this.volts[0] - this.volts[1], v2 = this.volts[2] - this.volts[3], g = this.g;
      this.cur = [g[0][0] * v1 + g[0][1] * v2 + this.ic[0], g[1][0] * v1 + g[1][1] * v2 + this.ic[1]];
      this.current = this.cur[0];
    },
    stepFinished: function () {
      this.v = [this.volts[0] - this.volts[1], this.volts[2] - this.volts[3]];
      this.i = [this.cur[0], this.cur[1]];
    },
    getPostCurrent: function (k) { var c = this.cur || [0, 0]; return [c[0], -c[0], c[1], -c[1]][k]; },
    draw: function (R) {
      var c = R.ctx, P = this.getPosts(), G = this.geom();
      var mid = this.at(0.5, 16);
      var cA = { x: mid.x - G.ux * 10, y: mid.y - G.uy * 10 }, cB = { x: mid.x + G.ux * 10, y: mid.y + G.uy * 10 };
      // primary leads
      R.lead(P[0].x, P[0].y, cA.x - G.px * 16, cA.y - G.py * 16, this.volts[0], this.volts[0]);
      R.lead(P[1].x, P[1].y, cA.x + G.px * 16, cA.y + G.py * 16, this.volts[1], this.volts[1]);
      R.lead(P[2].x, P[2].y, cB.x - G.px * 16, cB.y - G.py * 16, this.volts[2], this.volts[2]);
      R.lead(P[3].x, P[3].y, cB.x + G.px * 16, cB.y + G.py * 16, this.volts[3], this.volts[3]);
      c.lineWidth = 2;
      var coil = function (cx, cy, dirSign, v1, v2) {
        R.gradientStroke({ x: cx - G.px * 16, y: cy - G.py * 16 }, { x: cx + G.px * 16, y: cy + G.py * 16 }, v1, v2);
        c.beginPath();
        var ang = Math.atan2(G.py, G.px);
        for (var i = 0; i < 4; i++) {
          var o = -12 + i * 8;
          c.arc(cx + G.px * o, cy + G.py * o, 4, ang + (dirSign > 0 ? Math.PI / 2 : -Math.PI / 2) + Math.PI, ang + (dirSign > 0 ? Math.PI / 2 : -Math.PI / 2), dirSign > 0);
        }
        c.stroke();
      };
      coil(cA.x, cA.y, 1, this.volts[0], this.volts[1]);
      coil(cB.x, cB.y, -1, this.volts[2], this.volts[3]);
      c.strokeStyle = R.fg; c.lineWidth = 1.5;
      c.beginPath();
      c.moveTo(mid.x - G.ux * 2 - G.px * 16, mid.y - G.uy * 2 - G.py * 16); c.lineTo(mid.x - G.ux * 2 + G.px * 16, mid.y - G.uy * 2 + G.py * 16);
      c.moveTo(mid.x + G.ux * 2 - G.px * 16, mid.y + G.uy * 2 - G.py * 16); c.lineTo(mid.x + G.ux * 2 + G.px * 16, mid.y + G.uy * 2 + G.py * 16);
      c.stroke();
      var cur = this.cur || [0, 0];
      var pa = function (cx, cy, s) { return { x: cx + G.px * 16 * s, y: cy + G.py * 16 * s }; };
      R.dotsPath([P[0], pa(cA.x, cA.y, -1), pa(cA.x, cA.y, 1), P[1]], this.curcount);
      R.dotsPath([P[2], pa(cB.x, cB.y, -1), pa(cB.x, cB.y, 1), P[3]], this.curcount2 || 0);
      this.drawValue(R, "1:" + Number(this.num("ratio").toPrecision(3)), 52);
    },
    drawDots: function () {},
    advanceDots: function (k) { var c = this.cur || [0, 0]; this.curcount = (this.curcount + c[0] * k) % 1e6; this.curcount2 = ((this.curcount2 || 0) + c[1] * k) % 1e6; },
    getInfo: function () {
      var c = this.cur || [0, 0];
      return ["Transformer " + this.id, "Ratio 1:" + this.num("ratio"),
              "Primary " + fmt(this.volts[0] - this.volts[1], "V") + ", " + fmt(c[0], "A"),
              "Secondary " + fmt(this.volts[2] - this.volts[3], "V") + ", " + fmt(c[1], "A")];
    }
  });

  // ------------------------------------------------------------------
  // Sources
  // ------------------------------------------------------------------
  var WAVES = [["dc", "DC"], ["sine", "Sine"], ["square", "Square"], ["triangle", "Triangle"],
               ["sawtooth", "Sawtooth"], ["pulse", "Pulse"], ["noise", "Noise"]];

  function waveValue(p, t) {
    var A = p.amp, f = p.freq, off = p.offset, ph = (p.phase || 0) * Math.PI / 180;
    var w = 2 * Math.PI * f * t + ph;
    var frac = ((w / (2 * Math.PI)) % 1 + 1) % 1;
    switch (p.wave) {
      case "dc": return off + A;
      case "sine": return off + A * Math.sin(w);
      case "square": return off + (frac < (p.duty === undefined ? 0.5 : p.duty) ? A : -A);
      case "triangle": return off + A * (frac < 0.5 ? 4 * frac - 1 : 3 - 4 * frac);
      case "sawtooth": return off + A * (2 * frac - 1);
      case "pulse": return off + (frac < (p.duty || 0.5) ? A : 0);
      case "noise": return off + A * (Math.random() * 2 - 1);
    }
    return off;
  }
  CF.waveValue = waveValue;

  var VoltageSource = define("dcvoltage", Element, {
    title: "DC voltage source", category: "Sources", prefix: "V", bodyLen: 24, defaultGroundPost: 0,
    fields: [F("voltage", "Voltage", 5, "V")],
    getVoltageSourceCount: function () { return 1; },
    value: function () { return this.num("voltage"); },
    // post 0 = negative terminal, post 1 = positive terminal
    stamp: function (sim) {
      if (this.timeVarying()) sim.stampVoltageSource(this.nodes[1], this.nodes[0], this.vs[0], 0);
      else sim.stampVoltageSource(this.nodes[1], this.nodes[0], this.vs[0], this.value(0));
    },
    timeVarying: function () { return false; },
    doStep: function (sim) { if (this.timeVarying()) sim.updateVoltageSource(this.vs[0], this.value(sim.t + sim.timeStep)); },
    setCurrent: function (j, c) { this.current = -c; },
    voltDiff: function () { return this.volts[1] - this.volts[0]; },
    valueText: function () { return fmt(this.value(0), "V"); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, G = this.geom();
      // battery: long plate (+) near post 1, short plate (-) near post 0
      c.lineWidth = 3;
      c.strokeStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(ab[0].x - G.px * 7, ab[0].y - G.py * 7); c.lineTo(ab[0].x + G.px * 7, ab[0].y + G.py * 7); c.stroke();
      c.strokeStyle = R.color(this.volts[1]);
      c.beginPath(); c.moveTo(ab[1].x - G.px * 15, ab[1].y - G.py * 15); c.lineTo(ab[1].x + G.px * 15, ab[1].y + G.py * 15); c.stroke();
      var pp = this.atd(this.bodyRange()[1] + 6, 14); R.label("+", pp.x, pp.y);
      this.drawValue(R, this.valueText(), -26);
    },
    getInfo: function () {
      var a = [this.title + " " + this.id, "V = " + this.valueText(), "I = " + fmt(this.current, "A")];
      a.push("P delivered = " + fmt(this.voltDiff() * this.current, "W"));
      return a;
    }
  });

  define("acvoltage", VoltageSource, {
    title: "Signal generator", category: "Sources", prefix: "V", bodyLen: 32,
    fields: [F("wave", "Waveform", "sine", "", { type: "select", options: WAVES }),
             F("amp", "Amplitude (peak)", 5, "V"), F("freq", "Frequency", 1000, "Hz", { min: 0 }),
             F("offset", "DC offset", 0, "V"), F("phase", "Phase", 0, "\u00b0"), F("duty", "Duty cycle", 0.5, "", { min: 0, max: 1 })],
    timeVarying: function () { return this.props.wave !== "dc"; },
    params: function () {
      return { wave: this.props.wave, amp: this.num("amp"), freq: this.num("freq"), offset: this.num("offset"),
               phase: this.num("phase"), duty: this.num("duty") };
    },
    value: function (t) { return waveValue(this.params(), t); },
    valueText: function () {
      var p = this.params();
      if (p.wave === "dc") return fmt(p.amp + p.offset, "V");
      return fmt(p.amp, "V") + " " + fmt(p.freq, "Hz");
    },
    draw: function (R) {
      var G = this.geom(), c = R.ctx, m = this.at(0.5), r = 16;
      var a = this.atd(this.geom().len / 2 - r), b = this.atd(this.geom().len / 2 + r);
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath(); c.arc(m.x, m.y, r, 0, 7); c.stroke();
      // waveform glyph
      c.save(); c.translate(m.x, m.y); c.rotate(Math.atan2(G.uy, G.ux) + Math.PI / 2);
      c.beginPath();
      var wv = this.props.wave;
      for (var i = 0; i <= 20; i++) {
        var x = -10 + i, f = i / 20, y;
        if (wv === "square" || wv === "pulse") y = f < 0.5 ? -6 : 6;
        else if (wv === "triangle") y = f < 0.5 ? 6 - 24 * f : -6 + 24 * (f - 0.5);
        else if (wv === "sawtooth") y = 6 - 12 * f;
        else if (wv === "dc") y = 0;
        else if (wv === "noise") y = Math.sin(i * 7.3) * 5;
        else y = -6 * Math.sin(f * 2 * Math.PI);
        if (i === 0) c.moveTo(x, y); else c.lineTo(x, y);
      }
      c.stroke(); c.restore();
      var pp = this.atd(this.geom().len / 2 + r + 6, 12); R.label("+", pp.x, pp.y);
      this.drawValue(R, this.valueText(), -28);
    },
    getInfo: function () {
      var p = this.params();
      return ["Signal generator " + this.id, p.wave + ", " + this.valueText(), "V now = " + fmt(this.voltDiff(), "V"), "I = " + fmt(this.current, "A")];
    }
  });

  define("rail", VoltageSource, {
    title: "Voltage rail", category: "Sources", prefix: "V", postCount: 1,
    groundedPosts: function () { return [0]; },
    fields: [F("voltage", "Voltage", 5, "V")],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    stamp: function (sim) { sim.stampVoltageSource(this.nodes[0], 0, this.vs[0], this.num("voltage")); },
    doStep: function () {},
    setCurrent: function (j, c) { this.current = c; },
    getPostCurrent: function () { return this.current; },
    voltDiff: function () { return this.volts[0]; },
    draw: function (R) {
      var c = R.ctx, G = this.geom();
      var dir = (this.x2 === this.x1 + 64 && this.y2 === this.y1) ? { x: 0, y: -1 } : { x: G.ux, y: G.uy };
      var e = { x: this.x1 + dir.x * 16, y: this.y1 + dir.y * 16 };
      R.lead(this.x1, this.y1, e.x, e.y, this.volts[0], this.volts[0]);
      c.strokeStyle = R.color(this.volts[0]); c.lineWidth = 2.5;
      c.beginPath(); c.moveTo(e.x - dir.y * 10, e.y + dir.x * 10); c.lineTo(e.x + dir.y * 10, e.y - dir.x * 10); c.stroke();
      R.label(this.valueText(), e.x + dir.x * 10, e.y + dir.y * 10);
    },
    getBox: function () { return { x1: this.x1 - 16, y1: this.y1 - 32, x2: this.x1 + 16, y2: this.y1 + 4 }; },
    getInfo: function () { return ["Voltage rail " + this.id, "V = " + this.valueText(), "I = " + fmt(this.current, "A")]; }
  });

  define("currentsource", Element, {
    title: "Current source", category: "Sources", prefix: "I", bodyLen: 32,
    fields: [F("current", "Current", 0.01, "A")],
    // current flows from post 0 through the source and out of post 1
    stamp: function (sim) { sim.stampCurrentSource(this.nodes[0], this.nodes[1], this.num("current")); },
    calculateCurrent: function () { this.current = this.num("current"); },
    valueText: function () { return fmt(this.num("current"), "A"); },
    connectsInternally: function () { return false; },
    draw: function (R) {
      var G = this.geom(), c = R.ctx, m = this.at(0.5), r = 16;
      var a = this.atd(G.len / 2 - r), b = this.atd(G.len / 2 + r);
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath(); c.arc(m.x, m.y, r, 0, 7); c.stroke();
      c.beginPath(); c.moveTo(m.x - G.ux * 9, m.y - G.uy * 9); c.lineTo(m.x + G.ux * 9, m.y + G.uy * 9); c.stroke();
      c.beginPath(); c.moveTo(m.x + G.ux * 10, m.y + G.uy * 10);
      c.lineTo(m.x + G.ux * 3 + G.px * 5, m.y + G.uy * 3 + G.py * 5); c.lineTo(m.x + G.ux * 3 - G.px * 5, m.y + G.uy * 3 - G.py * 5);
      c.closePath(); c.fillStyle = R.fg; c.fill();
      this.drawValue(R, this.valueText(), -28);
    },
    getInfo: function () { return ["Current source " + this.id, "I = " + this.valueText(), "V across = " + fmt(this.volts[1] - this.volts[0], "V")]; }
  });

  // ------------------------------------------------------------------
  // Semiconductors
  // ------------------------------------------------------------------
  /** Shockley diode with optional reverse breakdown, shared by D/Zener/LED. */
  function diodeSetup(el) {
    var Is = Math.max(el.num("is"), 1e-30), n = Math.max(el.num("n"), 0.1);
    el.vt = n * VT;
    el.Is = Is;
    el.vcrit = el.vt * Math.log(el.vt / (Math.SQRT2 * Is));
    var bv = el.num("bv") || 0;
    el.bv = bv;
    // breakdown knee: 5 mA at V = -BV
    el.bvt = VT;
    el.bvEff = bv > 0 ? bv - el.bvt * Math.log(5e-3 / Is) : 0;
    el.vzcrit = el.bvt * Math.log(el.bvt / (Math.SQRT2 * Is));
  }

  function diodeStep(el, sim, n0, n1, v, key) {
    var last = el[key] === undefined ? 0 : el[key];
    var lim;
    if (v >= 0 || !el.bv) {
      lim = CF.pnjlim(v, last, el.vt, el.vcrit);
      v = lim[0];
    } else {
      // limit in the breakdown direction using the mirrored junction voltage
      var vn = -v - el.bvEff, vo = -last - el.bvEff;
      lim = CF.pnjlim(vn, vo, el.bvt, el.vzcrit);
      v = -(lim[0] + el.bvEff);
    }
    if (lim[1] || Math.abs(v - last) > 1e-4) sim.converged = false;
    el[key] = v;
    var ef = Math.exp(v / el.vt);
    var I = el.Is * (ef - 1), g = el.Is * ef / el.vt + sim.gmin;
    if (el.bv) {
      var eb = Math.exp(-(v + el.bvEff) / el.bvt);
      I -= el.Is * eb;
      g += el.Is * eb / el.bvt;
    }
    sim.stampConductance(n0, n1, g);
    sim.stampCurrentSource(n0, n1, I - g * v);
    return I;
  }

  function diodeCurrent(el, v) {
    var I = el.Is * (Math.exp(Math.min(v / el.vt, 700)) - 1);
    if (el.bv) I -= el.Is * Math.exp(Math.min(-(v + el.bvEff) / el.bvt, 700));
    return I;
  }

  var Diode = define("diode", Element, {
    title: "Diode", category: "Semiconductors", prefix: "D", bodyLen: 16,
    fields: [F("model", "Model", "1N4148", "", { type: "select", options: [["1N4148", "1N4148 (signal)"], ["1N4007", "1N4007 (rectifier)"], ["1N5819", "1N5819 (Schottky)"], ["custom", "Custom"]] }),
             F("is", "Saturation current Is", 2.52e-9, "A"), F("n", "Emission coefficient N", 1.752, ""), F("bv", "Breakdown voltage (0 = none)", 100, "V")],
    models: { "1N4148": { is: 2.52e-9, n: 1.752, bv: 100 }, "1N4007": { is: 7.03e-9, n: 1.81, bv: 1000 },
              "1N5819": { is: 3e-6, n: 1.1, bv: 40 } },
    setup: function () { this.applyModel(); diodeSetup(this); },
    applyModel: function () {
      var m = this.models && this.models[this.props.model];
      if (m) for (var k in m) this.props[k] = m[k];
    },
    isNonLinear: function () { return true; },
    reset: function () { Element.prototype.reset.call(this); this.lastV = 0; },
    stamp: function () { diodeSetup(this); },
    doStep: function (sim) { diodeStep(this, sim, this.nodes[0], this.nodes[1], this.voltDiff(), "lastV"); },
    calculateCurrent: function () { this.current = diodeCurrent(this, this.voltDiff()); },
    drawSymbol: function (R, ab, extra) {
      var c = R.ctx, G = this.geom(), w = 8;
      c.fillStyle = R.color(this.volts[0]);
      c.strokeStyle = R.fg; c.lineWidth = 1.5;
      c.beginPath();
      c.moveTo(ab[0].x + G.px * w, ab[0].y + G.py * w);
      c.lineTo(ab[0].x - G.px * w, ab[0].y - G.py * w);
      c.lineTo(ab[1].x, ab[1].y);
      c.closePath();
      c.globalAlpha = 0.35; c.fill(); c.globalAlpha = 1; c.stroke();
      c.lineWidth = 2.5; c.strokeStyle = R.color(this.volts[1]);
      c.beginPath();
      c.moveTo(ab[1].x + G.px * w, ab[1].y + G.py * w); c.lineTo(ab[1].x - G.px * w, ab[1].y - G.py * w);
      if (extra === "zener") {
        c.moveTo(ab[1].x + G.px * w, ab[1].y + G.py * w); c.lineTo(ab[1].x + G.px * w - G.ux * 4, ab[1].y + G.py * w - G.uy * 4);
        c.moveTo(ab[1].x - G.px * w, ab[1].y - G.py * w); c.lineTo(ab[1].x - G.px * w + G.ux * 4, ab[1].y - G.py * w + G.uy * 4);
      } else if (extra === "schottky") {
        c.moveTo(ab[1].x + G.px * w, ab[1].y + G.py * w); c.lineTo(ab[1].x + G.px * w + G.ux * 3, ab[1].y + G.py * w + G.uy * 3);
        c.moveTo(ab[1].x - G.px * w, ab[1].y - G.py * w); c.lineTo(ab[1].x - G.px * w - G.ux * 3, ab[1].y - G.py * w - G.uy * 3);
      }
      c.stroke();
    },
    draw: function (R) {
      var ab = this.drawLeads(R);
      this.drawSymbol(R, ab, this.props.model === "1N5819" ? "schottky" : "");
      this.drawValue(R, this.props.model !== "custom" ? this.props.model : "", -16);
    },
    getInfo: function () {
      var a = ["Diode " + this.id + " (" + this.props.model + ")"];
      this.basicInfo(a); a.push("P = " + fmt(this.power(), "W"));
      return a;
    }
  });

  define("zener", Diode, {
    title: "Zener diode", prefix: "D",
    fields: [F("bv", "Zener voltage", 5.6, "V"), F("is", "Saturation current Is", 1e-14, "A"), F("n", "Emission coefficient N", 1, "")],
    models: null,
    draw: function (R) { var ab = this.drawLeads(R); this.drawSymbol(R, ab, "zener"); this.drawValue(R, fmt(this.num("bv"), "V"), -16); },
    getInfo: function () { var a = ["Zener diode " + this.id, "Vz = " + fmt(this.num("bv"), "V")]; this.basicInfo(a); a.push("P = " + fmt(this.power(), "W")); return a; }
  });

  var LED_COLORS = { red: [1.8, "#ff3030"], orange: [1.9, "#ff8c1a"], yellow: [2.0, "#ffd60a"],
                     green: [2.1, "#2fe26a"], blue: [3.0, "#3b82ff"], white: [3.1, "#f4f6ff"] };
  define("led", Diode, {
    title: "LED", category: "Outputs", prefix: "D",
    fields: [F("color", "Colour", "red", "", { type: "select", options: Object.keys(LED_COLORS).map(function (k) { return [k, k]; }) }),
             F("imax", "Full brightness current", 0.02, "A")],
    models: null,
    setup: function () {
      var c = LED_COLORS[this.props.color] || LED_COLORS.red;
      // N = 2; choose Is so that I = 10 mA at the colour's forward voltage
      this.props.n = 2; this.props.is = 0.01 / Math.exp(c[0] / (2 * VT)); this.props.bv = 0;
      diodeSetup(this);
    },
    stamp: function () { this.setup(); },
    draw: function (R) {
      var ab = this.drawLeads(R), c = R.ctx, m = this.at(0.5);
      var col = (LED_COLORS[this.props.color] || LED_COLORS.red)[1];
      var b = Math.max(0, Math.min(1, this.current / Math.max(this.num("imax"), 1e-6)));
      if (b > 0.005) {
        var g = c.createRadialGradient(m.x, m.y, 1, m.x, m.y, 34);
        g.addColorStop(0, hexA(col, 0.95 * b)); g.addColorStop(1, hexA(col, 0));
        c.fillStyle = g; c.beginPath(); c.arc(m.x, m.y, 34, 0, 7); c.fill();
      }
      c.strokeStyle = R.fg; c.lineWidth = 1.5;
      c.fillStyle = hexA(col, 0.25 + 0.75 * b);
      c.beginPath(); c.arc(m.x, m.y, 13, 0, 7); c.fill(); c.stroke();
      this.drawSymbol(R, ab, "");
      var G = this.geom();
      c.strokeStyle = col; c.lineWidth = 1.5;
      for (var i = 0; i < 2; i++) {
        var o = this.at(0.5, -14 - 0 * i), sx = o.x + G.ux * (i * 6 - 4), sy = o.y + G.uy * (i * 6 - 4);
        c.beginPath(); c.moveTo(sx, sy); c.lineTo(sx - G.px * 8 + G.ux * 4, sy - G.py * 8 + G.uy * 4); c.stroke();
      }
    },
    getInfo: function () {
      var a = ["LED " + this.id + " (" + this.props.color + ")"]; this.basicInfo(a);
      a.push("Brightness " + Math.round(100 * Math.max(0, Math.min(1, this.current / this.num("imax")))) + "%");
      if (this.current > 0.05) a.push("\u26a0 Too much current: add a resistor.");
      return a;
    }
  });

  function hexA(hex, a) {
    var r = parseInt(hex.substr(1, 2), 16), g = parseInt(hex.substr(3, 2), 16), b = parseInt(hex.substr(5, 2), 16);
    return "rgba(" + r + "," + g + "," + b + "," + Math.max(0, Math.min(1, a)) + ")";
  }

  // Bipolar transistor: Ebers-Moll transport model with junction limiting.
  var BJT = define("npn", Element, {
    title: "NPN transistor", category: "Semiconductors", prefix: "Q", postCount: 3, pol: 1,
    fields: [F("beta", "Forward beta (hFE)", 100, ""), F("betar", "Reverse beta", 1, ""), F("is", "Saturation current Is", 1e-14, "A")],
    // posts: base at (x1,y1); collector and emitter at x2 offset +/-16
    getPosts: function () {
      var c = this.at(1, -16), e = this.at(1, 16);
      return [{ x: this.x1, y: this.y1 }, { x: Math.round(c.x), y: Math.round(c.y) }, { x: Math.round(e.x), y: Math.round(e.y) }];
    },
    isNonLinear: function () { return true; },
    reset: function () { Element.prototype.reset.call(this); this.vbe = 0; this.vbc = 0; this.ib = this.ic = this.ie = 0; },
    setup: function () { this.reset(); },
    model: function (vbe, vbc, gmin) {
      var Is = this.num("is"), Bf = Math.max(this.num("beta"), 1e-3), Br = Math.max(this.num("betar"), 1e-3);
      var ebe = Math.exp(vbe / VT), ebc = Math.exp(vbc / VT);
      var If = Is * (ebe - 1), Ir = Is * (ebc - 1);
      var gF = Is * ebe / VT + gmin, gR = Is * ebc / VT + gmin;
      return {
        ic: If - Ir - Ir / Br, ib: If / Bf + Ir / Br,
        dic_dbe: gF, dic_dbc: -gR * (1 + 1 / Br), dib_dbe: gF / Bf, dib_dbc: gR / Br
      };
    },
    doStep: function (sim) {
      var p = this.pol, vb = this.volts[0], vc = this.volts[1], ve = this.volts[2];
      var Is = this.num("is"), vcrit = VT * Math.log(VT / (Math.SQRT2 * Is));
      var vbe = p * (vb - ve), vbc = p * (vb - vc);
      var l1 = CF.pnjlim(vbe, this.vbe, VT, vcrit), l2 = CF.pnjlim(vbc, this.vbc, VT, vcrit);
      vbe = l1[0]; vbc = l2[0];
      if (l1[1] || l2[1] || Math.abs(vbe - this.vbe) > 1e-4 || Math.abs(vbc - this.vbc) > 1e-4) sim.converged = false;
      this.vbe = vbe; this.vbc = vbc;
      var m = this.model(vbe, vbc, sim.gmin);
      // terminal currents (into device) in the real polarity
      var I = [p * m.ib, p * m.ic, -p * (m.ib + m.ic)];
      var Jb = [m.dib_dbe + m.dib_dbc, -m.dib_dbc, -m.dib_dbe];
      var Jc = [m.dic_dbe + m.dic_dbc, -m.dic_dbc, -m.dic_dbe];
      var Je = [-(Jb[0] + Jc[0]), -(Jb[1] + Jc[1]), -(Jb[2] + Jc[2])];
      // linearisation point consistent with the limited junction voltages
      var V0 = [0, -p * vbc, -p * vbe];
      sim.stampDevice(this.nodes, I, [Jb, Jc, Je], V0);
    },
    calculateCurrent: function () {
      var p = this.pol;
      var m = this.model(p * (this.volts[0] - this.volts[2]), p * (this.volts[0] - this.volts[1]), 0);
      this.ib = p * m.ib; this.ic = p * m.ic; this.ie = -(this.ib + this.ic);
      this.current = this.ic;
    },
    getPostCurrent: function (k) { return [this.ib, this.ic, this.ie][k] || 0; },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), P = this.getPosts();
      var bar = this.atd(G.len - 16);       // base bar centre
      var circ = this.atd(G.len - 8);
      c.strokeStyle = R.fg; c.lineWidth = 1.2;
      c.beginPath(); c.arc(circ.x, circ.y, 20, 0, 7); c.stroke();
      R.lead(this.x1, this.y1, bar.x, bar.y, this.volts[0], this.volts[0]);
      c.lineWidth = 4; c.strokeStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(bar.x - G.px * 12, bar.y - G.py * 12); c.lineTo(bar.x + G.px * 12, bar.y + G.py * 12); c.stroke();
      var cj = { x: bar.x - G.px * 6, y: bar.y - G.py * 6 }, ej = { x: bar.x + G.px * 6, y: bar.y + G.py * 6 };
      var cEnd = this.at(1, -16), eEnd = this.at(1, 16);
      var cMid = { x: cEnd.x - G.ux * 6 + G.px * 4, y: cEnd.y - G.uy * 6 + G.py * 4 };
      var eMid = { x: eEnd.x - G.ux * 6 - G.px * 4, y: eEnd.y - G.uy * 6 - G.py * 4 };
      R.lead(cj.x, cj.y, cMid.x, cMid.y, this.volts[1], this.volts[1]);
      R.lead(cMid.x, cMid.y, P[1].x, P[1].y, this.volts[1], this.volts[1]);
      R.lead(ej.x, ej.y, eMid.x, eMid.y, this.volts[2], this.volts[2]);
      R.lead(eMid.x, eMid.y, P[2].x, P[2].y, this.volts[2], this.volts[2]);
      // emitter arrow
      var from = this.pol > 0 ? ej : eMid, to = this.pol > 0 ? eMid : ej;
      var ax = to.x - from.x, ay = to.y - from.y, al = Math.hypot(ax, ay) || 1;
      ax /= al; ay /= al;
      var tip = { x: from.x + ax * al * 0.8, y: from.y + ay * al * 0.8 };
      c.fillStyle = R.color(this.volts[2]);
      c.beginPath(); c.moveTo(tip.x, tip.y);
      c.lineTo(tip.x - ax * 7 - ay * 4, tip.y - ay * 7 + ax * 4); c.lineTo(tip.x - ax * 7 + ay * 4, tip.y - ay * 7 - ax * 4);
      c.closePath(); c.fill();
      R.dots(this.x1, this.y1, bar.x, bar.y, this.curB || 0);
      R.dots(P[1].x, P[1].y, cMid.x, cMid.y, -(this.curC || 0));
      R.dots(cMid.x, cMid.y, cj.x, cj.y, -(this.curC || 0));
      R.dots(ej.x, ej.y, eMid.x, eMid.y, this.curE ? -this.curE : 0);
      R.dots(eMid.x, eMid.y, P[2].x, P[2].y, this.curE ? -this.curE : 0);
    },
    drawDots: function () {},
    advanceDots: function (k) {
      this.curB = ((this.curB || 0) + this.ib * k) % 1e6;
      this.curC = ((this.curC || 0) + this.ic * k) % 1e6;
      this.curE = ((this.curE || 0) + this.ie * k) % 1e6;
    },
    getBox: function () {
      var P = this.getPosts();
      var xs = [P[0].x, P[1].x, P[2].x], ys = [P[0].y, P[1].y, P[2].y];
      return { x1: Math.min.apply(null, xs) - 14, y1: Math.min.apply(null, ys) - 14, x2: Math.max.apply(null, xs) + 14, y2: Math.max.apply(null, ys) + 14 };
    },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () {
      var vbe = this.volts[0] - this.volts[2], vce = this.volts[1] - this.volts[2];
      var p = this.pol, region;
      if (p * vbe < 0.5) region = "cut off";
      else if (p * vce < 0.25) region = "saturated";
      else region = "active";
      return [this.title + " " + this.id + " (\u03b2 = " + this.num("beta") + ")",
              "Ic = " + fmt(this.ic, "A"), "Ib = " + fmt(this.ib, "A"),
              "Vbe = " + fmt(vbe, "V"), "Vce = " + fmt(vce, "V"),
              "Region: " + region, "P = " + fmt(vce * this.ic + vbe * this.ib, "W")];
    }
  });
  define("pnp", BJT, { title: "PNP transistor", pol: -1 });

  // MOSFET: square-law (SPICE level 1) with channel-length modulation.
  var MOS = define("nmos", Element, {
    title: "N-channel MOSFET", category: "Semiconductors", prefix: "M", postCount: 3, pol: 1,
    fields: [F("vt", "Threshold voltage", 1.5, "V"), F("beta", "Transconductance \u03b2 (Kp\u00b7W/L)", 0.02, "A/V\u00b2"),
             F("lambda", "Channel-length modulation \u03bb", 0.01, "1/V")],
    getPosts: BJT.prototype.getPosts,           // gate, drain, source
    getBox: BJT.prototype.getBox, distanceTo: BJT.prototype.distanceTo,
    connectsInternally: function (a, b) { return a !== 0 && b !== 0; },
    isNonLinear: function () { return true; },
    reset: function () { Element.prototype.reset.call(this); this.vgs = 0; this.vds = 0; this.ids = 0; },
    setup: function () { this.reset(); },
    model: function (vgs, vds) {
      var vt = this.num("vt"), beta = this.num("beta"), lam = this.num("lambda");
      var vov = vgs - vt, r = { ids: 0, gm: 0, gds: 0 };
      if (vov <= 0) return r;
      var cl = 1 + lam * vds;
      if (vds < vov) {
        r.ids = beta * (vov * vds - vds * vds / 2) * cl;
        r.gm = beta * vds * cl;
        r.gds = beta * (vov - vds) * cl + lam * beta * (vov * vds - vds * vds / 2);
      } else {
        r.ids = beta / 2 * vov * vov * cl;
        r.gm = beta * vov * cl;
        r.gds = lam * beta / 2 * vov * vov;
      }
      return r;
    },
    doStep: function (sim) {
      var p = this.pol, vg = this.volts[0], vd = this.volts[1], vs = this.volts[2];
      var vt = this.num("vt");
      var vgs = p * (vg - vs), vds = p * (vd - vs);
      // SPICE-style limiting: limit the gate voltage against whichever
      // terminal currently acts as the source, then limit Vds.
      var vgsN, vdsN;
      if (this.vds >= 0) {
        vgsN = CF.fetlim(vgs, this.vgs, vt);
        vdsN = limvds(vds, this.vds);
      } else {
        var vgd = vgs - vds, vgdOld = this.vgs - this.vds;
        var vgdN = CF.fetlim(vgd, vgdOld, vt);
        vdsN = -limvds(-(vgs - vgdN), -this.vds);
        vgsN = vgdN + vdsN;
      }
      if (Math.abs(vgsN - this.vgs) > 1e-4 || Math.abs(vdsN - this.vds) > 1e-4) sim.converged = false;
      this.vgs = vgsN; this.vds = vdsN;
      var swap = vdsN < 0;
      var gsEff = swap ? vgsN - vdsN : vgsN, dsEff = swap ? -vdsN : vdsN;
      var m = this.model(gsEff, dsEff);
      var gds = m.gds + sim.gmin, gm = m.gm;
      var I, Jd;
      // V0 relative: gate = p*vgs, drain = p*vds, source = 0 (pol-space map)
      var V0 = [p * vgsN, p * vdsN, 0];
      if (!swap) {
        // current into drain = p*ids
        I = [0, p * m.ids, -p * m.ids];
        Jd = [gm, gds, -(gm + gds)];
      } else {
        // roles swapped: current into (physical) source terminal = p*ids
        I = [0, -p * m.ids, p * m.ids];
        var Js = [gm, -(gm + gds), gds]; // d(current into source)/d[g, d, s]
        Jd = [-Js[0], -Js[1], -Js[2]];
      }
      sim.stampDevice(this.nodes, I, [[0, 0, 0], Jd, [-Jd[0], -Jd[1], -Jd[2]]], V0);
    },
    calculateCurrent: function () {
      var p = this.pol, vgs = p * (this.volts[0] - this.volts[2]), vds = p * (this.volts[1] - this.volts[2]);
      var m = vds >= 0 ? this.model(vgs, vds) : this.model(vgs - vds, -vds);
      this.ids = vds >= 0 ? p * m.ids : -p * m.ids;
      this.current = this.ids;
    },
    getPostCurrent: function (k) { return [0, this.ids, -this.ids][k]; },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), P = this.getPosts();
      var gate = this.atd(G.len - 20), chan = this.atd(G.len - 14);
      R.lead(this.x1, this.y1, gate.x, gate.y, this.volts[0], this.volts[0]);
      c.lineWidth = 2.5; c.strokeStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(gate.x - G.px * 12, gate.y - G.py * 12); c.lineTo(gate.x + G.px * 12, gate.y + G.py * 12); c.stroke();
      c.strokeStyle = R.fg; c.lineWidth = 3;
      c.beginPath();
      [-14, -4, 6].forEach(function (o) {
        c.moveTo(chan.x + G.px * (o - 2), chan.y + G.py * (o - 2)); c.lineTo(chan.x + G.px * (o + 6), chan.y + G.py * (o + 6));
      });
      c.stroke();
      var dT = { x: chan.x - G.px * 12, y: chan.y - G.py * 12 }, sT = { x: chan.x + G.px * 12, y: chan.y + G.py * 12 };
      var dC = this.at(1, -12), sC = this.at(1, 12);
      R.lead(dT.x, dT.y, dC.x, dC.y, this.volts[1], this.volts[1]); R.lead(dC.x, dC.y, P[1].x, P[1].y, this.volts[1], this.volts[1]);
      R.lead(sT.x, sT.y, sC.x, sC.y, this.volts[2], this.volts[2]); R.lead(sC.x, sC.y, P[2].x, P[2].y, this.volts[2], this.volts[2]);
      // body arrow on the middle segment
      var mid = { x: chan.x, y: chan.y }, end = this.at(1, 0);
      R.lead(mid.x, mid.y, sC.x - G.px * 12, sC.y - G.py * 12, this.volts[2], this.volts[2]);
      var dir = this.pol > 0 ? 1 : -1;
      var tip = dir > 0 ? { x: mid.x + G.ux * 2, y: mid.y + G.uy * 2 } : { x: mid.x + G.ux * 9, y: mid.y + G.uy * 9 };
      c.fillStyle = R.color(this.volts[2]);
      c.beginPath(); c.moveTo(tip.x, tip.y);
      c.lineTo(tip.x + dir * G.ux * 6 + G.px * 4, tip.y + dir * G.uy * 6 + G.py * 4);
      c.lineTo(tip.x + dir * G.ux * 6 - G.px * 4, tip.y + dir * G.uy * 6 - G.py * 4); c.closePath(); c.fill();
      void end;
      R.dots(P[1].x, P[1].y, dC.x, dC.y, -(this.curcount)); R.dots(dC.x, dC.y, dT.x, dT.y, -(this.curcount));
      R.dots(sT.x, sT.y, sC.x, sC.y, -this.curcount); R.dots(sC.x, sC.y, P[2].x, P[2].y, -this.curcount);
    },
    drawDots: function () {},
    getInfo: function () {
      var p = this.pol, vgs = this.volts[0] - this.volts[2], vds = this.volts[1] - this.volts[2];
      var vov = p * vgs - this.num("vt"), region = vov <= 0 ? "off" : (p * vds < vov ? "linear (ohmic)" : "saturation");
      return [this.title + " " + this.id, "Id = " + fmt(this.ids, "A"), "Vgs = " + fmt(vgs, "V"), "Vds = " + fmt(vds, "V"),
              "Region: " + region, "P = " + fmt(vds * this.ids, "W")];
    }
  });
  function limvds(vnew, vold) {
    if (vold >= 3.5) {
      if (vnew > vold) vnew = Math.min(vnew, 3 * vold + 2);
      else if (vnew < 3.5) vnew = Math.max(vnew, 2);
    } else {
      if (vnew > vold) vnew = Math.min(vnew, 4);
      else vnew = Math.max(vnew, -0.5);
    }
    return vnew;
  }
  define("pmos", MOS, { title: "P-channel MOSFET", pol: -1 });

  // JFET (Shichman-Hodges), gate junction ignored.
  define("njfet", MOS, {
    title: "N-channel JFET", prefix: "J", pol: 1,
    fields: [F("vt", "Pinch-off voltage Vto", -2, "V"), F("beta", "\u03b2", 1e-3, "A/V\u00b2"), F("lambda", "\u03bb", 0.01, "1/V")],
    model: function (vgs, vds) {
      // Shichman-Hodges: same form as MOS with beta' = 2*beta
      var save = this.props.beta; this.props.beta = 2 * this.num("beta");
      var r = MOS.prototype.model.call(this, vgs, vds);
      this.props.beta = save; return r;
    },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), P = this.getPosts(), chan = this.atd(G.len - 14);
      R.lead(this.x1, this.y1, chan.x, chan.y, this.volts[0], this.volts[0]);
      c.lineWidth = 4; c.strokeStyle = R.fg;
      c.beginPath(); c.moveTo(chan.x - G.px * 14, chan.y - G.py * 14); c.lineTo(chan.x + G.px * 14, chan.y + G.py * 14); c.stroke();
      var dC = this.at(1, -12), sC = this.at(1, 12);
      R.lead(chan.x - G.px * 10, chan.y - G.py * 10, dC.x, dC.y, this.volts[1], this.volts[1]); R.lead(dC.x, dC.y, P[1].x, P[1].y, this.volts[1], this.volts[1]);
      R.lead(chan.x + G.px * 10, chan.y + G.py * 10, sC.x, sC.y, this.volts[2], this.volts[2]); R.lead(sC.x, sC.y, P[2].x, P[2].y, this.volts[2], this.volts[2]);
      var tip = { x: chan.x - G.ux * 2, y: chan.y - G.uy * 2 };
      c.fillStyle = R.color(this.volts[0]);
      c.beginPath(); c.moveTo(tip.x, tip.y); c.lineTo(tip.x - G.ux * 7 + G.px * 4, tip.y - G.uy * 7 + G.py * 4);
      c.lineTo(tip.x - G.ux * 7 - G.px * 4, tip.y - G.uy * 7 - G.py * 4); c.closePath(); c.fill();
      R.dots(P[1].x, P[1].y, dC.x, dC.y, -this.curcount); R.dots(sC.x, sC.y, P[2].x, P[2].y, -this.curcount);
    }
  });

  // Op-amp: output is a voltage source following
  //   Vout = Vmid + Vhalf * tanh(A * (V+ - V-) / Vhalf)
  // which is linear with gain A near zero and saturates smoothly at the rails.
  define("opamp", Element, {
    title: "Op-amp", category: "Analog ICs", prefix: "U", postCount: 3,
    fields: [F("gain", "Open-loop gain", 100000, ""), F("vmax", "Positive rail", 15, "V"), F("vmin", "Negative rail", -15, "V"),
             F("gbw", "Gain-bandwidth (0 = ideal)", 1e6, "Hz")],
    // posts: -in (x1, y1-16), +in (x1, y1+16), out (x2,y2)
    getPosts: function () {
      var a = this.at(0, -16), b = this.at(0, 16);
      return [{ x: Math.round(a.x), y: Math.round(a.y) }, { x: Math.round(b.x), y: Math.round(b.y) }, { x: this.x2, y: this.y2 }];
    },
    getVoltageSourceCount: function () { return 1; },
    isNonLinear: function () { return true; },
    connectsInternally: function (a, b) { return a === 2 || b === 2; },
    groundedPosts: function () { return [2]; },
    reset: function () { Element.prototype.reset.call(this); this.lastVd = 0; this.vout = 0; this.vstate = 0; },
    setup: function () { this.reset(); },
    stamp: function (sim) {
      // output voltage source to ground; the input-dependent row is added per iteration
      sim.stampVoltageSource(this.nodes[2], 0, this.vs[0], 0);
    },
    startIteration: function (sim) {
      // Optional single-pole roll-off: the output can't move faster than the
      // gain-bandwidth product allows (approximated by a first-order lag on
      // the target output, explicit in time).
      this.dtStep = sim.timeStep;
    },
    curve: function (vd) {
      var hi = this.num("vmax"), lo = this.num("vmin"), mid = (hi + lo) / 2, half = Math.max((hi - lo) / 2, 1e-3);
      var A = Math.max(this.num("gain"), 1);
      var x = A * vd / half, th = Math.tanh(x);
      return [mid + half * th + 0 * mid, A * (1 - th * th)];
    },
    doStep: function (sim) {
      var vd = this.volts[1] - this.volts[0];
      var hi = this.num("vmax"), lo = this.num("vmin"), mid = (hi + lo) / 2;
      // shift so that vd = 0 gives Vout = mid, as the tanh is centred
      var cur = this.curve(vd), last = this.curve(this.lastVd);
      if (Math.abs(cur[0] - last[0]) > 1e-5 || Math.abs(vd - this.lastVd) > 1e-6) sim.converged = false;
      this.lastVd = vd;
      var r = sim.vsRow(this.vs[0]), g = cur[1];
      var n = this.nodes;
      if (n[1] > 0) sim.A[r][n[1] - 1] += g;
      if (n[0] > 0) sim.A[r][n[0] - 1] -= g;
      sim.b[r] = -(cur[0] - g * vd);
      void mid;
    },
    setCurrent: function (j, c) { this.current = -c; }, // current flowing out of the output pin
    calculateCurrent: function () {},
    getPostCurrent: function (k) { return k === 2 ? -this.current : 0; },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), P = this.getPosts();
      var a = this.at(0, -16), b = this.at(0, 16);
      var t0 = this.atd(16), tip = this.atd(G.len - 16);
      var ia = { x: t0.x - G.px * 16, y: t0.y - G.py * 16 }, ib = { x: t0.x + G.px * 16, y: t0.y + G.py * 16 };
      R.lead(P[0].x, P[0].y, ia.x, ia.y, this.volts[0], this.volts[0]);
      R.lead(P[1].x, P[1].y, ib.x, ib.y, this.volts[1], this.volts[1]);
      R.lead(tip.x, tip.y, this.x2, this.y2, this.volts[2], this.volts[2]);
      c.strokeStyle = R.fg; c.lineWidth = 2; c.fillStyle = R.bodyFill;
      c.beginPath();
      c.moveTo(t0.x - G.px * 28, t0.y - G.py * 28); c.lineTo(t0.x + G.px * 28, t0.y + G.py * 28); c.lineTo(tip.x, tip.y); c.closePath();
      c.fill(); c.stroke();
      c.fillStyle = R.textColor; c.font = "bold 14px system-ui"; c.textAlign = "center"; c.textBaseline = "middle";
      var mi = { x: ia.x + G.ux * 8, y: ia.y + G.uy * 8 }, pl = { x: ib.x + G.ux * 8, y: ib.y + G.uy * 8 };
      c.fillText("\u2212", mi.x, mi.y); c.fillText("+", pl.x, pl.y);
      R.dots(tip.x, tip.y, this.x2, this.y2, this.curcount);
      void a; void b;
    },
    drawDots: function () {},
    getBox: function () {
      var P = this.getPosts(), xs = [P[0].x, P[1].x, P[2].x, this.at(0, -28).x, this.at(0, 28).x], ys = [P[0].y, P[1].y, P[2].y, this.at(0, -28).y, this.at(0, 28).y];
      return { x1: Math.min.apply(null, xs) - 4, y1: Math.min.apply(null, ys) - 4, x2: Math.max.apply(null, xs) + 4, y2: Math.max.apply(null, ys) + 4 };
    },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () {
      return ["Op-amp " + this.id, "V+ = " + fmt(this.volts[1], "V"), "V\u2212 = " + fmt(this.volts[0], "V"),
              "Vout = " + fmt(this.volts[2], "V"), "Iout = " + fmt(this.current, "A"),
              "Rails " + fmt(this.num("vmin"), "V") + " to " + fmt(this.num("vmax"), "V")];
    }
  });

  // ------------------------------------------------------------------
  // Meters and probes
  // ------------------------------------------------------------------
  define("voltmeter", Element, {
    title: "Voltmeter", category: "Meters", prefix: "VM", bodyLen: 40,
    connectsInternally: function () { return false; },
    draw: function (R) {
      var G = this.geom(), c = R.ctx, m = this.at(0.5);
      var a = this.atd(G.len / 2 - 18), b = this.atd(G.len / 2 + 18);
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      meterFace(R, m, fmt(this.voltDiff(), "V"), "V");
    },
    drawDots: function () {},
    getInfo: function () { return ["Voltmeter " + this.id, "V = " + fmt(this.voltDiff(), "V"), "(post 1 minus post 2)"]; }
  });

  define("ammeter", Element, {
    title: "Ammeter", category: "Meters", prefix: "AM", bodyLen: 40,
    drawDots: function (R) {
      // dots on the leads only, so they don't run across the dial
      var r = this.bodyRange(), a = this.atd(r[0]), b = this.atd(r[1]);
      R.dots(this.x1, this.y1, a.x, a.y, this.curcount);
      R.dots(b.x, b.y, this.x2, this.y2, this.curcount - r[1]);
    },
    getVoltageSourceCount: function () { return 1; },
    stamp: function (sim) { sim.stampVoltageSource(this.nodes[0], this.nodes[1], this.vs[0], 0); },
    setCurrent: function (j, c) { this.current = c; },
    draw: function (R) {
      var G = this.geom(), m = this.at(0.5);
      var a = this.atd(G.len / 2 - 18), b = this.atd(G.len / 2 + 18);
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      meterFace(R, m, fmt(this.current, "A"), "A");
    },
    getInfo: function () { return ["Ammeter " + this.id, "I = " + fmt(this.current, "A"), "(positive from post 1 to post 2)"]; }
  });

  function meterFace(R, m, text, sym) {
    var c = R.ctx;
    c.fillStyle = R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
    c.beginPath(); c.arc(m.x, m.y, 18, 0, 7); c.fill(); c.stroke();
    c.fillStyle = R.textColor; c.font = "bold 15px system-ui"; c.textAlign = "center"; c.textBaseline = "middle";
    c.fillText(sym, m.x, m.y + 1);
    c.font = "bold 12px ui-monospace, monospace";
    c.fillStyle = R.accent;
    c.fillText(text, m.x, m.y - 28);
  }

  define("probe", Element, {
    title: "Scope probe", category: "Meters", prefix: "P", postCount: 1,
    fields: [F("name", "Trace name", "", "", { type: "text" })],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    connectsInternally: function () { return false; },
    getPostCurrent: function () { return 0; },
    traceName: function () { return this.props.name || this.id; },
    draw: function (R) {
      var c = R.ctx;
      R.lead(this.x1, this.y1, this.x1 + 10, this.y1 - 10, this.volts[0], this.volts[0]);
      c.fillStyle = R.probeColor ? R.probeColor(this) : R.accent;
      c.beginPath(); c.arc(this.x1 + 14, this.y1 - 14, 6, 0, 7); c.fill();
      R.label(this.traceName() + " " + fmt(this.volts[0], "V"), this.x1 + 22, this.y1 - 26, "left");
    },
    getBox: function () { return { x1: this.x1 - 4, y1: this.y1 - 24, x2: this.x1 + 24, y2: this.y1 + 4 }; },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () { return ["Scope probe " + this.traceName(), "V = " + fmt(this.volts[0], "V")]; }
  });

  // ------------------------------------------------------------------
  // DC motor: R + back-EMF, with a simple rotor model
  // ------------------------------------------------------------------
  define("motor", Element, {
    title: "DC motor", category: "Outputs", prefix: "MOT", bodyLen: 40,
    fields: [F("resistance", "Winding resistance", 2, "\u03a9"), F("kv", "Motor constant", 0.01, "V\u00b7s/rad"),
             F("inertia", "Rotor inertia", 1e-5, "kg\u00b7m\u00b2"), F("friction", "Friction", 1e-6, "N\u00b7m\u00b7s")],
    getInternalNodeCount: function () { return 1; },
    getVoltageSourceCount: function () { return 1; },
    setup: function () { this.reset(); },
    reset: function () { Element.prototype.reset.call(this); this.omega = 0; this.angle = 0; },
    stamp: function (sim) {
      sim.stampResistor(this.nodes[0], this.nodes[2], Math.max(this.num("resistance"), 1e-3));
      sim.stampVoltageSource(this.nodes[2], this.nodes[1], this.vs[0], 0);
    },
    doStep: function (sim) { sim.updateVoltageSource(this.vs[0], this.num("kv") * this.omega); },
    setCurrent: function (j, c) { this.current = c; },
    stepFinished: function (sim) {
      var k = this.num("kv"), J = Math.max(this.num("inertia"), 1e-12), b = this.num("friction");
      this.omega += sim.timeStep * (k * this.current - b * this.omega) / J;
      this.angle += this.omega * sim.timeStep;
    },
    draw: function (R) {
      var G = this.geom(), c = R.ctx, m = this.at(0.5);
      var a = this.atd(G.len / 2 - 18), b = this.atd(G.len / 2 + 18);
      R.lead(this.x1, this.y1, a.x, a.y, this.volts[0], this.volts[0]);
      R.lead(b.x, b.y, this.x2, this.y2, this.volts[1], this.volts[1]);
      c.fillStyle = R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath(); c.arc(m.x, m.y, 18, 0, 7); c.fill(); c.stroke();
      // rotor spokes show visible rotation (slowed so it stays readable)
      var ang = (this.angle || 0) * (R.motorScale || 0.02);
      c.strokeStyle = R.accent; c.lineWidth = 2.5;
      for (var i = 0; i < 3; i++) {
        var t = ang + i * 2 * Math.PI / 3;
        c.beginPath(); c.moveTo(m.x, m.y); c.lineTo(m.x + Math.cos(t) * 13, m.y + Math.sin(t) * 13); c.stroke();
      }
      c.fillStyle = R.textColor; c.font = "bold 11px system-ui"; c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText("M", m.x, m.y - 26);
    },
    getInfo: function () {
      var rpm = this.omega * 60 / (2 * Math.PI);
      return ["DC motor " + this.id, "Speed = " + rpm.toFixed(0) + " rpm", "I = " + fmt(this.current, "A"),
              "Back-EMF = " + fmt(this.num("kv") * this.omega, "V"), "Torque = " + fmt(this.num("kv") * this.current, "N\u00b7m")];
    }
  });

  // ------------------------------------------------------------------
  // Chips (logic and mixed-signal)
  // ------------------------------------------------------------------
  /** Generic DIP-style box. pins: [{name, side: 'L'|'R', row, out}] */
  var Chip = inherit(Element, {
    chip: true, postCount: 0, width: 64,
    pins: [],
    rows: function () { var r = 0; for (var i = 0; i < this.pins.length; i++) r = Math.max(r, this.pins[i].row + 1); return r; },
    getPosts: function () {
      var out = [], w = this.width;
      for (var i = 0; i < this.pins.length; i++) {
        var p = this.pins[i];
        out.push({ x: this.x1 + (p.side === "L" ? 0 : w), y: this.y1 + p.row * 16 });
      }
      return out;
    },
    getBox: function () { return { x1: this.x1 + 8, y1: this.y1 - 12, x2: this.x1 + this.width - 8, y2: this.y1 + (this.rows() - 1) * 16 + 12 }; },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 - 8 && x <= b.x2 + 8 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    move: function (dx, dy) { Element.prototype.move.call(this, dx, dy); },
    rotate: function () {}, flip: function () {},
    getVoltageSourceCount: function () { var n = 0; for (var i = 0; i < this.pins.length; i++) if (this.pins[i].out) n++; return n; },
    connectsInternally: function () { return false; },
    groundedPosts: function () { var r = []; for (var i = 0; i < this.pins.length; i++) if (this.pins[i].out) r.push(i); return r; },
    outIndex: function (pinIdx) { var n = 0; for (var i = 0; i < pinIdx; i++) if (this.pins[i].out) n++; return n; },
    stamp: function (sim) {
      for (var i = 0; i < this.pins.length; i++)
        if (this.pins[i].out) sim.stampVoltageSource(this.nodes[i], this.groundNode ? this.nodes[this.groundNode] : 0, this.vs[this.outIndex(i)], 0);
    },
    setCurrent: function (j, c) { (this.outCur = this.outCur || [])[j] = c; },
    getPostCurrent: function (k) {
      if (!this.pins[k] || !this.pins[k].out || !this.outCur) return this.pinCurrent ? this.pinCurrent(k) : 0;
      return this.outCur[this.outIndex(k)] || 0;
    },
    high: function () { return this.num("vhigh") || 5; },
    isHigh: function (i) { return this.volts[i] > (this.high() / 2); },
    setOut: function (sim, pinIdx, v) { sim.updateVoltageSource(this.vs[this.outIndex(pinIdx)], v); },
    draw: function (R) {
      var c = R.ctx, P = this.getPosts(), w = this.width, h = (this.rows() - 1) * 16 + 24;
      for (var i = 0; i < this.pins.length; i++) {
        var p = this.pins[i], x = P[i].x, y = P[i].y;
        var x2 = p.side === "L" ? x + 12 : x - 12;
        R.lead(x, y, x2, y, this.volts[i], this.volts[i]);
      }
      c.fillStyle = R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      roundRect(c, this.x1 + 12, this.y1 - 12, w - 24, h, 4); c.fill(); c.stroke();
      c.font = "10px system-ui"; c.textBaseline = "middle"; c.fillStyle = R.textColor;
      for (i = 0; i < this.pins.length; i++) {
        var q = this.pins[i];
        c.textAlign = q.side === "L" ? "left" : "right";
        var tx = q.side === "L" ? this.x1 + 16 : this.x1 + w - 16;
        var name = q.name;
        if (q.bar) { // overbar
          var tw = c.measureText(name).width;
          var sx = q.side === "L" ? tx : tx - tw;
          c.beginPath(); c.moveTo(sx, P[i].y - 7); c.lineTo(sx + tw, P[i].y - 7); c.strokeStyle = R.textColor; c.lineWidth = 1; c.stroke();
        }
        if (q.clock) {
          var cx = q.side === "L" ? this.x1 + 12 : this.x1 + w - 12, sgn = q.side === "L" ? 1 : -1;
          c.beginPath(); c.moveTo(cx, P[i].y - 5); c.lineTo(cx + sgn * 7, P[i].y); c.lineTo(cx, P[i].y + 5);
          c.strokeStyle = R.fg; c.lineWidth = 1.2; c.stroke();
          tx += sgn * 8;
        }
        c.fillText(name, tx, P[i].y);
        if (q.out) {
          // state dot
          var on = this.isHigh(i);
          c.fillStyle = on ? R.logicHighColor : R.logicLowColor;
          c.beginPath(); c.arc(P[i].x + (q.side === "L" ? 7 : -7), P[i].y - 6, 2.5, 0, 7); c.fill();
          c.fillStyle = R.textColor;
        }
      }
      c.font = "bold 11px system-ui"; c.textAlign = "center"; c.textBaseline = "bottom";
      c.fillText(this.chipLabel || this.title, this.x1 + w / 2, this.y1 - 14);
      if (this.drawExtra) this.drawExtra(R);
    },
    drawDots: function () {},
    getInfo: function () {
      var a = [this.title + " " + this.id];
      var P = this.pins;
      for (var i = 0; i < P.length; i++) a.push(P[i].name + ": " + fmt(this.volts[i], "V") + (this.isLogicPin(i) ? (this.isHigh(i) ? " (H)" : " (L)") : ""));
      return a;
    },
    isLogicPin: function () { return true; }
  });
  CF.Chip = Chip;

  function roundRect(c, x, y, w, h, r) {
    c.beginPath(); c.moveTo(x + r, y); c.lineTo(x + w - r, y); c.quadraticCurveTo(x + w, y, x + w, y + r);
    c.lineTo(x + w, y + h - r); c.quadraticCurveTo(x + w, y + h, x + w - r, y + h); c.lineTo(x + r, y + h);
    c.quadraticCurveTo(x, y + h, x, y + h - r); c.lineTo(x, y + r); c.quadraticCurveTo(x, y, x + r, y); c.closePath();
  }
  CF.roundRect = roundRect;

  var LOGIC_FIELDS = [F("vhigh", "Logic high voltage", 5, "V")];

  // --- Logic input / output / clock -----------------------------------
  define("logicin", Element, {
    title: "Logic input", category: "Logic", prefix: "IN", postCount: 1,
    groundedPosts: function () { return [0]; },
    fields: [F("state", "State", false, "", { type: "bool" }), F("vhigh", "High voltage", 5, "V")],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    getVoltageSourceCount: function () { return 1; },
    stamp: function (sim) { sim.stampVoltageSource(this.nodes[0], 0, this.vs[0], this.props.state ? this.num("vhigh") : 0); },
    setCurrent: function (j, c) { this.current = c; },
    getPostCurrent: function () { return this.current; },
    interactive: true,
    onClick: function () { this.props.state = !this.props.state; return "restamp"; },
    draw: function (R) {
      var c = R.ctx, on = !!this.props.state;
      R.lead(this.x1, this.y1, this.x1 - 12, this.y1, this.volts[0], this.volts[0]);
      c.fillStyle = on ? R.logicHighColor : R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      roundRect(c, this.x1 - 40, this.y1 - 11, 28, 22, 5); c.fill(); c.stroke();
      c.fillStyle = on ? "#06210f" : R.textColor; c.font = "bold 13px system-ui"; c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText(on ? "H" : "L", this.x1 - 26, this.y1 + 1);
    },
    getBox: function () { return { x1: this.x1 - 42, y1: this.y1 - 13, x2: this.x1 + 2, y2: this.y1 + 13 }; },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () { return ["Logic input " + this.id, this.props.state ? "High" : "Low", "Click to toggle."]; }
  });

  define("logicout", Element, {
    title: "Logic output", category: "Logic", prefix: "OUT", postCount: 1,
    fields: [F("vhigh", "Logic high voltage", 5, "V")],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    connectsInternally: function () { return false; },
    getPostCurrent: function () { return 0; },
    draw: function (R) {
      var c = R.ctx, on = this.volts[0] > this.num("vhigh") / 2;
      R.lead(this.x1, this.y1, this.x1 + 12, this.y1, this.volts[0], this.volts[0]);
      if (on) {
        var g = c.createRadialGradient(this.x1 + 26, this.y1, 2, this.x1 + 26, this.y1, 26);
        g.addColorStop(0, "rgba(60,255,130,0.6)"); g.addColorStop(1, "rgba(60,255,130,0)");
        c.fillStyle = g; c.beginPath(); c.arc(this.x1 + 26, this.y1, 26, 0, 7); c.fill();
      }
      c.fillStyle = on ? R.logicHighColor : R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath(); c.arc(this.x1 + 26, this.y1, 13, 0, 7); c.fill(); c.stroke();
      c.fillStyle = on ? "#06210f" : R.textColor; c.font = "bold 13px system-ui"; c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText(on ? "H" : "L", this.x1 + 26, this.y1 + 1);
    },
    getBox: function () { return { x1: this.x1 - 2, y1: this.y1 - 15, x2: this.x1 + 42, y2: this.y1 + 15 }; },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () { return ["Logic output " + this.id, fmt(this.volts[0], "V"), this.volts[0] > this.num("vhigh") / 2 ? "High" : "Low"]; }
  });

  define("clock", Element, {
    title: "Clock", category: "Logic", prefix: "CLK", postCount: 1,
    groundedPosts: function () { return [0]; },
    fields: [F("freq", "Frequency", 100, "Hz", { min: 0 }), F("vhigh", "High voltage", 5, "V"), F("duty", "Duty cycle", 0.5, "")],
    getPosts: function () { return [{ x: this.x1, y: this.y1 }]; },
    getVoltageSourceCount: function () { return 1; },
    stamp: function (sim) { sim.stampVoltageSource(this.nodes[0], 0, this.vs[0], 0); },
    doStep: function (sim) {
      var t = sim.t + sim.timeStep, f = this.num("freq"), ph = ((t * f) % 1 + 1) % 1;
      sim.updateVoltageSource(this.vs[0], ph < this.num("duty") ? this.num("vhigh") : 0);
    },
    setCurrent: function (j, c) { this.current = c; },
    getPostCurrent: function () { return this.current; },
    draw: function (R) {
      var c = R.ctx, on = this.volts[0] > this.num("vhigh") / 2;
      R.lead(this.x1, this.y1, this.x1 - 12, this.y1, this.volts[0], this.volts[0]);
      c.fillStyle = R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      roundRect(c, this.x1 - 44, this.y1 - 12, 32, 24, 4); c.fill(); c.stroke();
      c.strokeStyle = on ? R.logicHighColor : R.fg; c.lineWidth = 1.6;
      c.beginPath(); c.moveTo(this.x1 - 40, this.y1 + 5); c.lineTo(this.x1 - 34, this.y1 + 5); c.lineTo(this.x1 - 34, this.y1 - 5);
      c.lineTo(this.x1 - 26, this.y1 - 5); c.lineTo(this.x1 - 26, this.y1 + 5); c.lineTo(this.x1 - 18, this.y1 + 5); c.lineTo(this.x1 - 18, this.y1 - 5); c.stroke();
      R.label(fmt(this.num("freq"), "Hz"), this.x1 - 28, this.y1 - 22);
    },
    getBox: function () { return { x1: this.x1 - 46, y1: this.y1 - 14, x2: this.x1 + 2, y2: this.y1 + 14 }; },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () { return ["Clock " + this.id, fmt(this.num("freq"), "Hz"), this.volts[0] > 2.5 ? "High" : "Low"]; }
  });

  // --- Gates ----------------------------------------------------------
  // Gates sample their inputs at the start of each time step, so every gate
  // has a propagation delay of one step, which keeps rings and latches stable.
  var Gate = inherit(Element, {
    category: "Logic", prefix: "U", inputs: 2, invert: false, postCount: 3,
    fields: [F("inputs", "Inputs", 2, "", { type: "select", options: [[2, "2"], [3, "3"], [4, "4"]] }), F("vhigh", "Logic high voltage", 5, "V")],
    nIn: function () { return this.single ? 1 : Math.max(2, Math.min(4, Number(this.props.inputs) || 2)); },
    getPosts: function () {
      var n = this.nIn(), out = [];
      for (var i = 0; i < n; i++) {
        var off = n === 1 ? 0 : (i - (n - 1) / 2) * 16;
        if (n === 2) off = i === 0 ? -16 : 16;
        var p = this.at(0, off); out.push({ x: Math.round(p.x), y: Math.round(p.y) });
      }
      out.push({ x: this.x2, y: this.y2 });
      return out;
    },
    getVoltageSourceCount: function () { return 1; },
    connectsInternally: function (a, b) { var o = this.nIn(); return a === o || b === o; },
    groundedPosts: function () { return [this.nIn()]; },
    reset: function () { Element.prototype.reset.call(this); this.state = this.invert ? true : false; if (this.single && this.invert) this.state = true; },
    setup: function () { this.reset(); },
    stamp: function (sim) { var n = this.nIn(); sim.stampVoltageSource(this.nodes[n], 0, this.vs[0], 0); },
    startIteration: function () {
      var n = this.nIn(), hi = this.num("vhigh") / 2, ins = [];
      for (var i = 0; i < n; i++) ins.push(this.volts[i] > hi);
      var r = this.fn(ins);
      this.state = this.invert ? !r : r;
    },
    doStep: function (sim) { sim.updateVoltageSource(this.vs[0], this.state ? this.num("vhigh") : 0); },
    setCurrent: function (j, c) { this.current = c; },
    getPostCurrent: function (k) { return k === this.nIn() ? this.current : 0; },
    draw: function (R) {
      var c = R.ctx, G = this.geom(), n = this.nIn(), P = this.getPosts();
      var bodyStart = 16, bodyEnd = G.len - 16 - (this.invert ? 8 : 0);
      var h = Math.max(32, (n - 1) * 16 + 16) / 2 + 2;
      for (var i = 0; i < n; i++) {
        var q = this.atd(bodyStart + (this.orShape ? 6 : 0), (i - (n - 1) / 2) * (n === 2 ? 32 : 16));
        R.lead(P[i].x, P[i].y, q.x, q.y, this.volts[i], this.volts[i]);
      }
      var outStart = this.atd(G.len - 16);
      R.lead(outStart.x, outStart.y, this.x2, this.y2, this.volts[n], this.volts[n]);
      c.save();
      c.translate(this.x1, this.y1); c.rotate(Math.atan2(G.uy, G.ux));
      c.fillStyle = R.bodyFill; c.strokeStyle = R.fg; c.lineWidth = 2;
      c.beginPath();
      var x0 = bodyStart, x1 = bodyEnd, w = x1 - x0;
      if (this.shape === "and") {
        c.moveTo(x0, -h); c.lineTo(x0 + w / 2, -h); c.arc(x0 + w / 2, 0, h, -Math.PI / 2, Math.PI / 2); c.lineTo(x0, h); c.closePath();
      } else if (this.shape === "or") {
        c.moveTo(x0, -h); c.quadraticCurveTo(x0 + w * 0.6, -h, x1, 0); c.quadraticCurveTo(x0 + w * 0.6, h, x0, h);
        c.quadraticCurveTo(x0 + 12, 0, x0, -h); c.closePath();
        if (this.xor) { c.fill(); c.stroke(); c.beginPath(); c.moveTo(x0 - 6, -h); c.quadraticCurveTo(x0 + 6, 0, x0 - 6, h); }
      } else { // buffer / not triangle
        c.moveTo(x0, -h * 0.8); c.lineTo(x1, 0); c.lineTo(x0, h * 0.8); c.closePath();
      }
      c.fill(); c.stroke();
      if (this.invert) { c.beginPath(); c.arc(x1 + 4, 0, 4, 0, 7); c.fill(); c.stroke(); }
      c.restore();
      // output state indicator
      c.fillStyle = this.state ? R.logicHighColor : R.logicLowColor;
      c.beginPath(); c.arc(this.x2 - G.ux * 6 - G.px * 6, this.y2 - G.uy * 6 - G.py * 6, 2.5, 0, 7); c.fill();
    },
    drawDots: function () {},
    getBox: function () {
      var P = this.getPosts(), G = this.geom(), n = this.nIn(), h = Math.max(32, (n - 1) * 16 + 16) / 2 + 4;
      var pts = P.concat([this.at(0.5, -h), this.at(0.5, h)]);
      var xs = pts.map(function (p) { return p.x; }), ys = pts.map(function (p) { return p.y; });
      void G;
      return { x1: Math.min.apply(null, xs) - 2, y1: Math.min.apply(null, ys) - 2, x2: Math.max.apply(null, xs) + 2, y2: Math.max.apply(null, ys) + 2 };
    },
    distanceTo: function (x, y) { var b = this.getBox(); return (x >= b.x1 && x <= b.x2 && y >= b.y1 && y <= b.y2) ? 0 : 1e9; },
    getInfo: function () {
      var n = this.nIn(), a = [this.title + " " + this.id], hi = this.num("vhigh") / 2, s = [];
      for (var i = 0; i < n; i++) s.push(this.volts[i] > hi ? "1" : "0");
      a.push("Inputs " + s.join(" ") + " \u2192 output " + (this.state ? "1" : "0"));
      return a;
    }
  });
  CF.Gate = Gate;

  define("and", Gate, { title: "AND gate", shape: "and", fn: function (a) { return a.every(Boolean); } });
  define("nand", Gate, { title: "NAND gate", shape: "and", invert: true, fn: function (a) { return a.every(Boolean); } });
  define("or", Gate, { title: "OR gate", shape: "or", orShape: true, fn: function (a) { return a.some(Boolean); } });
  define("nor", Gate, { title: "NOR gate", shape: "or", orShape: true, invert: true, fn: function (a) { return a.some(Boolean); } });
  define("xor", Gate, { title: "XOR gate", shape: "or", orShape: true, xor: true, fn: function (a) { return a.filter(Boolean).length % 2 === 1; } });
  define("xnor", Gate, { title: "XNOR gate", shape: "or", orShape: true, xor: true, invert: true, fn: function (a) { return a.filter(Boolean).length % 2 === 1; } });
  define("not", Gate, { title: "NOT gate (inverter)", shape: "buf", single: true, invert: true, postCount: 2,
                        fields: LOGIC_FIELDS, fn: function (a) { return a[0]; } });
  define("buffer", Gate, { title: "Buffer", shape: "buf", single: true, postCount: 2, fields: LOGIC_FIELDS, fn: function (a) { return a[0]; } });
  define("schmitt", Gate, {
    title: "Schmitt inverter", shape: "buf", single: true, invert: true, postCount: 2, fields: LOGIC_FIELDS,
    startIteration: function () {
      var v = this.volts[0], hi = this.num("vhigh");
      if (this.lastIn === undefined) this.lastIn = false;
      if (v > 0.6 * hi) this.lastIn = true; else if (v < 0.4 * hi) this.lastIn = false;
      this.state = !this.lastIn;
    },
    reset: function () { Gate.prototype.reset.call(this); this.lastIn = false; },
    drawExtra: null,
    draw: function (R) {
      Gate.prototype.draw.call(this, R);
      var c = R.ctx, m = this.at(0.45);
      c.strokeStyle = R.fg; c.lineWidth = 1.2;
      c.beginPath(); c.moveTo(m.x - 6, m.y + 3); c.lineTo(m.x - 1, m.y + 3); c.lineTo(m.x - 1, m.y - 3); c.lineTo(m.x + 4, m.y - 3);
      c.moveTo(m.x - 3, m.y + 3); c.lineTo(m.x + 1, m.y + 3); c.stroke();
    }
  });

  // --- Flip-flops and MSI chips ---------------------------------------
  define("dff", Chip, {
    title: "D flip-flop", category: "Logic", prefix: "U", chipLabel: "D FF",
    fields: LOGIC_FIELDS,
    pins: [{ name: "D", side: "L", row: 0 }, { name: "CLK", side: "L", row: 2, clock: true },
           { name: "Q", side: "R", row: 0, out: true }, { name: "Q", side: "R", row: 2, out: true, bar: true },
           { name: "R", side: "L", row: 3 }],
    reset: function () { Element.prototype.reset.call(this); this.q = false; this.lastClk = false; },
    setup: function () { this.reset(); },
    startIteration: function () {
      var clk = this.isHigh(1);
      if (clk && !this.lastClk) this.q = this.isHigh(0);
      if (this.isHigh(4)) this.q = false;
      this.lastClk = clk;
    },
    doStep: function (sim) { var h = this.high(); this.setOut(sim, 2, this.q ? h : 0); this.setOut(sim, 3, this.q ? 0 : h); }
  });

  define("jkff", Chip, {
    title: "JK flip-flop", category: "Logic", prefix: "U", chipLabel: "JK FF",
    fields: LOGIC_FIELDS,
    pins: [{ name: "J", side: "L", row: 0 }, { name: "CLK", side: "L", row: 1, clock: true }, { name: "K", side: "L", row: 2 },
           { name: "Q", side: "R", row: 0, out: true }, { name: "Q", side: "R", row: 2, out: true, bar: true }],
    reset: function () { Element.prototype.reset.call(this); this.q = false; this.lastClk = false; },
    setup: function () { this.reset(); },
    startIteration: function () {
      var clk = this.isHigh(1);
      // falling-edge triggered, like the 74HC73
      if (!clk && this.lastClk) {
        var j = this.isHigh(0), k = this.isHigh(2);
        if (j && k) this.q = !this.q; else if (j) this.q = true; else if (k) this.q = false;
      }
      this.lastClk = clk;
    },
    doStep: function (sim) { var h = this.high(); this.setOut(sim, 3, this.q ? h : 0); this.setOut(sim, 4, this.q ? 0 : h); }
  });

  define("counter", Chip, {
    title: "4-bit counter", category: "Logic", prefix: "U", chipLabel: "COUNTER", width: 96,
    fields: LOGIC_FIELDS.concat([F("modulus", "Counts", "16", "", { type: "select", options: [["16", "0 to 15 (binary)"], ["10", "0 to 9 (decade)"]] })]),
    pins: [{ name: "CLK", side: "L", row: 0, clock: true }, { name: "RST", side: "L", row: 3 },
           { name: "Q0", side: "R", row: 0, out: true }, { name: "Q1", side: "R", row: 1, out: true },
           { name: "Q2", side: "R", row: 2, out: true }, { name: "Q3", side: "R", row: 3, out: true }],
    reset: function () { Element.prototype.reset.call(this); this.count = 0; this.lastClk = false; },
    setup: function () { this.reset(); },
    startIteration: function () {
      var clk = this.isHigh(0);
      if (clk && !this.lastClk) this.count = (this.count + 1) % (Number(this.props.modulus) === 10 ? 10 : 16);
      if (this.isHigh(1)) this.count = 0;
      this.lastClk = clk;
    },
    doStep: function (sim) { for (var b = 0; b < 4; b++) this.setOut(sim, 2 + b, (this.count >> b) & 1 ? this.high() : 0); },
    drawExtra: function (R) {
      var c = R.ctx; c.font = "bold 14px ui-monospace, Menlo, monospace"; c.textAlign = "center"; c.textBaseline = "middle";
      c.fillStyle = R.accent; c.fillText(String(this.count), this.x1 + 36, this.y1 + 24);
    }
  });

  var SEG = [0x3f, 0x06, 0x5b, 0x4f, 0x66, 0x6d, 0x7d, 0x07, 0x7f, 0x6f, 0x77, 0x7c, 0x39, 0x5e, 0x79, 0x71];
  define("decoder7", Chip, {
    title: "BCD to 7-segment decoder", category: "Logic", prefix: "U", chipLabel: "BCD\u21927SEG",
    fields: LOGIC_FIELDS,
    pins: [{ name: "A", side: "L", row: 0 }, { name: "B", side: "L", row: 1 }, { name: "C", side: "L", row: 2 }, { name: "D", side: "L", row: 3 },
           { name: "a", side: "R", row: 0, out: true }, { name: "b", side: "R", row: 1, out: true }, { name: "c", side: "R", row: 2, out: true },
           { name: "d", side: "R", row: 3, out: true }, { name: "e", side: "R", row: 4, out: true }, { name: "f", side: "R", row: 5, out: true },
           { name: "g", side: "R", row: 6, out: true }],
    startIteration: function () {
      var v = 0; for (var i = 0; i < 4; i++) if (this.isHigh(i)) v |= 1 << i;
      this.seg = SEG[v];
    },
    doStep: function (sim) { for (var s = 0; s < 7; s++) this.setOut(sim, 4 + s, (this.seg >> s) & 1 ? this.high() : 0); }
  });

  define("seg7", Chip, {
    title: "7-segment display", category: "Outputs", prefix: "DS", chipLabel: "",
    fields: [F("color", "Colour", "red", "", { type: "select", options: Object.keys(LED_COLORS).map(function (k) { return [k, k]; }) }), F("vhigh", "Logic high voltage", 5, "V")],
    width: 80,
    pins: [{ name: "a", side: "L", row: 0 }, { name: "b", side: "L", row: 1 }, { name: "c", side: "L", row: 2 }, { name: "d", side: "L", row: 3 },
           { name: "e", side: "L", row: 4 }, { name: "f", side: "L", row: 5 }, { name: "g", side: "L", row: 6 }],
    getVoltageSourceCount: function () { return 0; },
    stamp: function () {},
    drawExtra: function (R) {
      var c = R.ctx, x = this.x1 + 34, y = this.y1, w = 22, h = 40, t = 4;
      var col = (LED_COLORS[this.props.color] || LED_COLORS.red)[1];
      var segs = [[0, 0, 1, 0], [1, 0, 1, 1], [1, 1, 1, 2], [0, 2, 1, 2], [0, 1, 0, 2], [0, 0, 0, 1], [0, 1, 1, 1]];
      c.fillStyle = "#111"; c.fillRect(x - 6, y - 6, w + 16, h + 22);
      for (var s = 0; s < 7; s++) {
        var on = this.isHigh(s), q = segs[s];
        c.strokeStyle = on ? col : "rgba(120,120,120,0.25)";
        c.lineWidth = t; c.lineCap = "round";
        if (on) { c.shadowColor = col; c.shadowBlur = 8; }
        c.beginPath(); c.moveTo(x + 2 + q[0] * w, y + q[1] * h / 2 + 4); c.lineTo(x + 2 + q[2] * w, y + q[3] * h / 2 + 4); c.stroke();
        c.shadowBlur = 0;
      }
      c.lineCap = "butt";
    },
    isLogicPin: function () { return true; }
  });

  // --- 555 timer (behavioural) ----------------------------------------
  define("timer555", Chip, {
    title: "555 timer", category: "Analog ICs", prefix: "U", chipLabel: "555",
    width: 80, groundNode: 7,
    groundedPosts: function () { return []; },
    fields: [],
    pins: [{ name: "VCC", side: "L", row: 0 }, { name: "DIS", side: "L", row: 1 }, { name: "THR", side: "L", row: 2 }, { name: "TRIG", side: "L", row: 3 },
           { name: "RST", side: "R", row: 0 }, { name: "OUT", side: "R", row: 1, out: true }, { name: "CTRL", side: "R", row: 2 },
           { name: "GND", side: "R", row: 3 }],
    isNonLinear: function () { return true; },
    connectsInternally: function () { return true; },
    reset: function () { Element.prototype.reset.call(this); this.q = false; },
    setup: function () { this.reset(); },
    stamp: function (sim) {
      var N = this.nodes;
      // internal 5k/5k/5k divider: VCC-CTRL is 5k, CTRL-GND is 10k
      sim.stampResistor(N[0], N[6], 5000);
      sim.stampResistor(N[6], N[7], 10000);
      sim.stampVoltageSource(N[5], N[7], this.vs[0], 0);
    },
    startIteration: function () {
      var g = this.volts[7], vctl = this.volts[6] - g;
      var thr = this.volts[2] - g, trig = this.volts[3] - g, rst = this.volts[4] - g;
      if (trig < vctl / 2) this.q = true;
      else if (thr > vctl) this.q = false;
      if (rst < 0.7) this.q = false;
      this.vcc = this.volts[0] - g;
    },
    doStep: function (sim) {
      sim.updateVoltageSource(this.vs[0], this.q ? Math.max(0, this.vcc - 1.7) : 0);
      // discharge transistor: on when output is low
      sim.stampConductance(this.nodes[1], this.nodes[7], this.q ? 1e-9 : 1 / 10);
    },
    calculateCurrent: function () { this.disI = (this.volts[1] - this.volts[7]) * (this.q ? 1e-9 : 0.1); },
    pinCurrent: function (k) {
      var N = this.volts;
      if (k === 0) return (N[0] - N[6]) / 5000;
      if (k === 6) return -(N[0] - N[6]) / 5000 + (N[6] - N[7]) / 10000;
      if (k === 1) return this.disI || 0;
      if (k === 7) return -((N[6] - N[7]) / 10000) - (this.disI || 0) - (this.outCur ? this.outCur[0] || 0 : 0);
      return 0;
    },
    isLogicPin: function (i) { return i === 5; },
    high: function () { return Math.max(1, (this.volts[0] - this.volts[7]) || 5); }
  });

  // ------------------------------------------------------------------
  // Registry helpers
  // ------------------------------------------------------------------
  function create(type, x1, y1, x2, y2, props) {
    var C = registry[type];
    if (!C) throw new Error("Unknown part type: " + type);
    var e = new C(x1, y1, x2, y2, props);
    if (props) { // re-run setup so model-driven props stick
      for (var k in props) e.props[k] = props[k];
      e.setup();
    }
    return e;
  }

  function fromJSON(obj) {
    var e = create(obj.type, obj.x1, obj.y1, obj.x2, obj.y2, obj.p || obj.props || {});
    e.id = obj.id || "";
    return e;
  }

  CF.elements = registry;
  CF.elementOrder = order;
  CF.createElement = create;
  CF.elementFromJSON = fromJSON;
  CF.Element = Element;
  CF.defineElement = define;

  /** Load a saved circuit object into a fresh Simulator. */
  CF.loadCircuit = function (data, sim) {
    sim = sim || new CF.Simulator();
    var list = (data.elements || []).map(fromJSON);
    var s = data.settings || {};
    if (s.timeStep) sim.maxTimeStep = sim.timeStep = CF.parseValue(s.timeStep);
    if (s.method) sim.method = s.method;
    sim.setElements(list);
    return sim;
  };

  if (typeof module !== "undefined" && module.exports) module.exports = CF;
})(typeof globalThis !== "undefined" ? globalThis : this);
