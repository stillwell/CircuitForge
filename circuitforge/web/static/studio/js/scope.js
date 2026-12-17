/*
 * CircuitForge Studio — oscilloscope panel.
 *
 * Copyright (C) 2026 Robert Andrew Stillwell / Enlightec Ltd.
 * GPL-3.0-or-later.
 *
 * Each channel watches one part.  Samples are taken after every accepted
 * time step (not every animation frame), decimated to one min/max pair per
 * horizontal pixel, so fast signals are not aliased away.
 */
(function (root) {
  "use strict";
  var CF = root.CircuitForge = root.CircuitForge || {};
  var COLORS = ["#ffd23f", "#4cc9f0", "#f72585", "#7bf1a8", "#ff9f1c", "#b8b5ff"];

  function Channel(el, quantity) {
    this.el = el;
    this.quantity = quantity || "v";   // "v" | "i" | "p"
    this.reset();
  }
  Channel.prototype.reset = function () { this.buf = []; this.cur = null; };
  Channel.prototype.read = function () {
    var e = this.el;
    if (this.quantity === "i") return e.current;
    if (this.quantity === "p") return e.power ? e.power() : 0;
    if (e.getPosts().length === 1) return e.volts[0] || 0;
    if (e.type === "opamp" || e.type === "timer555" || e.chip || e.nIn) {
      // multi-pin parts: show the output pin voltage
      var P = e.getPosts();
      return e.volts[P.length - 1] || 0;
    }
    if (e.type === "npn" || e.type === "pnp") return e.volts[1] - e.volts[2];
    if (e.type === "nmos" || e.type === "pmos" || e.type === "njfet") return e.volts[1] - e.volts[2];
    return e.voltDiff ? e.voltDiff() : 0;
  };
  Channel.prototype.unit = function () { return this.quantity === "i" ? "A" : this.quantity === "p" ? "W" : "V"; };
  Channel.prototype.label = function () {
    var n = this.el.traceName ? this.el.traceName() : (this.el.id || this.el.title);
    return n + " " + (this.quantity === "i" ? "I" : this.quantity === "p" ? "P" : "V");
  };

  function Scope(canvas, sim) {
    this.canvas = canvas;
    this.sim = sim;
    this.channels = [];
    this.timePerDiv = 1e-3;
    this.divs = 10;
    this.autoTime = true;
    this.paused = false;
    this.lastT = -1;
    var self = this;
    this.onStep = function (s) { self.sample(s); };
    sim.listeners.push(this.onStep);
  }

  Scope.prototype.setSim = function (sim) {
    var i = this.sim.listeners.indexOf(this.onStep);
    if (i >= 0) this.sim.listeners.splice(i, 1);
    this.sim = sim;
    sim.listeners.push(this.onStep);
    this.clear();
  };

  Scope.prototype.has = function (el, q) {
    for (var i = 0; i < this.channels.length; i++) if (this.channels[i].el === el && this.channels[i].quantity === (q || "v")) return true;
    return false;
  };
  Scope.prototype.add = function (el, q) {
    if (this.has(el, q)) return;
    if (this.channels.length >= COLORS.length) this.channels.shift();
    var ch = new Channel(el, q);
    this.channels.push(ch);
    this.recolor();
  };
  Scope.prototype.remove = function (el, q) {
    this.channels = this.channels.filter(function (c) { return !(c.el === el && (!q || c.quantity === q)); });
    this.recolor();
  };
  Scope.prototype.recolor = function () {
    for (var i = 0; i < this.channels.length; i++) this.channels[i].color = COLORS[i % COLORS.length];
  };
  Scope.prototype.colorFor = function (el) {
    for (var i = 0; i < this.channels.length; i++) if (this.channels[i].el === el) return this.channels[i].color;
    return null;
  };
  Scope.prototype.clear = function () { for (var i = 0; i < this.channels.length; i++) this.channels[i].reset(); this.lastT = -1; };
  Scope.prototype.prune = function (elements) {
    this.channels = this.channels.filter(function (c) { return elements.indexOf(c.el) >= 0; });
    this.recolor();
  };

  /** Width of one decimation bucket in seconds. */
  Scope.prototype.bucket = function () {
    var w = Math.max(100, this.canvas.clientWidth || 600);
    return this.timePerDiv * this.divs / w;
  };

  Scope.prototype.sample = function (sim) {
    if (this.paused || !this.channels.length) return;
    var t = sim.t, bw = this.bucket(), maxLen = Math.ceil(this.divs * this.timePerDiv / bw) + 4;
    if (t < this.lastT) this.clear();
    this.lastT = t;
    var bi = Math.floor(t / bw);
    for (var i = 0; i < this.channels.length; i++) {
      var ch = this.channels[i], v = ch.read();
      if (!isFinite(v)) continue;
      var c = ch.cur;
      if (!c || c.bi !== bi) {
        if (c) { ch.buf.push(c); if (ch.buf.length > maxLen) ch.buf.splice(0, ch.buf.length - maxLen); }
        c = ch.cur = { bi: bi, t: t, min: v, max: v, last: v };
      } else {
        if (v < c.min) c.min = v;
        if (v > c.max) c.max = v;
        c.last = v;
      }
    }
  };

  /** Estimate frequency from rising mean crossings. */
  function stats(buf) {
    if (buf.length < 4) return null;
    var mn = Infinity, mx = -Infinity, sum = 0, sq = 0, i;
    for (i = 0; i < buf.length; i++) {
      mn = Math.min(mn, buf[i].min); mx = Math.max(mx, buf[i].max);
      var m = (buf[i].min + buf[i].max) / 2; sum += m; sq += m * m;
    }
    var mean = sum / buf.length, rms = Math.sqrt(sq / buf.length);
    var cross = [], hyst = (mx - mn) * 0.1, armed = false;
    for (i = 1; i < buf.length; i++) {
      var v = (buf[i].min + buf[i].max) / 2;
      if (v < mean - hyst) armed = true;
      if (armed && v > mean + hyst) { cross.push(buf[i].t); armed = false; }
    }
    var f = cross.length >= 2 ? (cross.length - 1) / (cross[cross.length - 1] - cross[0]) : 0;
    return { min: mn, max: mx, mean: mean, rms: rms, freq: f };
  }

  function niceScale(span) {
    // volts per division, 1-2-5 series, so the span fits in 8 divisions
    var raw = Math.max(span, 1e-12) / 8, p = Math.pow(10, Math.floor(Math.log10(raw))), m = raw / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
  }
  CF.niceScale = niceScale;

  Scope.prototype.draw = function (theme) {
    var cv = this.canvas, dpr = root.devicePixelRatio || 1;
    var W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    var c = cv.getContext("2d");
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.fillStyle = theme.scopeBg; c.fillRect(0, 0, W, H);
    var left = 6, right = W - 150, top = 6, bottom = H - 18, pw = right - left, ph = bottom - top;
    // grid
    c.strokeStyle = theme.scopeGrid; c.lineWidth = 1;
    c.beginPath();
    for (var i = 0; i <= this.divs; i++) { var x = left + pw * i / this.divs; c.moveTo(x + 0.5, top); c.lineTo(x + 0.5, bottom); }
    for (i = 0; i <= 8; i++) { var y = top + ph * i / 8; c.moveTo(left, y + 0.5); c.lineTo(right, y + 0.5); }
    c.stroke();
    c.strokeStyle = theme.scopeAxis; c.beginPath(); c.moveTo(left, top + ph / 2 + 0.5); c.lineTo(right, top + ph / 2 + 0.5); c.stroke();
    c.font = "11px ui-monospace, Menlo, monospace"; c.textBaseline = "alphabetic"; c.textAlign = "left";
    c.fillStyle = theme.scopeText;
    c.fillText(CF.formatValue(this.timePerDiv, "s") + "/div", left + 4, H - 5);
    if (!this.channels.length) {
      c.textAlign = "center"; c.fillStyle = theme.scopeText;
      c.fillText("Select a part and press \u201cScope\u201d (or drop a scope probe) to watch it here.", left + pw / 2, top + ph / 2 - 8);
      return;
    }
    var tEnd = this.sim.t, tStart = tEnd - this.timePerDiv * this.divs;
    var infoY = top + 12;
    for (var k = 0; k < this.channels.length; k++) {
      var ch = this.channels[k], buf = ch.cur ? ch.buf.concat([ch.cur]) : ch.buf;
      var st = stats(buf);
      var mn = st ? st.min : -1, mx = st ? st.max : 1;
      var span = Math.max(mx - mn, Math.max(Math.abs(mx), Math.abs(mn)) * 0.05, 1e-9);
      var vdiv = niceScale(span * 1.1), mid = (mx + mn) / 2;
      mid = Math.round(mid / vdiv) * vdiv;
      var sy = function (v) { return top + ph / 2 - (v - mid) / vdiv * (ph / 8); };
      c.strokeStyle = ch.color; c.lineWidth = 1.6; c.beginPath();
      var started = false;
      for (i = 0; i < buf.length; i++) {
        var b = buf[i];
        if (b.t < tStart) continue;
        var px = left + (b.t - tStart) / (tEnd - tStart) * pw;
        var y1 = sy(b.min), y2 = sy(b.max);
        if (!started) { c.moveTo(px, y1); started = true; } else c.lineTo(px, y1);
        if (y2 !== y1) c.lineTo(px, y2);
      }
      c.stroke();
      // readout
      c.textAlign = "left"; c.fillStyle = ch.color; c.font = "bold 11px system-ui, sans-serif";
      c.fillText(ch.label(), right + 8, infoY);
      c.font = "11px ui-monospace, Menlo, monospace"; c.fillStyle = theme.scopeText;
      var u = ch.unit(), v = ch.read();
      var lines = [CF.formatValue(v, u) + "  (" + CF.formatValue(vdiv, u) + "/div)"];
      if (st) {
        lines.push("max " + CF.formatValue(st.max, u) + " min " + CF.formatValue(st.min, u));
        if (st.freq > 0 && st.max - st.min > 1e-6) lines.push("f " + CF.formatValue(st.freq, "Hz") + " p-p " + CF.formatValue(st.max - st.min, u));
        else lines.push("avg " + CF.formatValue(st.mean, u));
      }
      for (i = 0; i < lines.length; i++) c.fillText(lines[i], right + 8, infoY + 13 * (i + 1));
      infoY += 13 * (lines.length + 1) + 4;
    }
  };

  CF.Scope = Scope;
  CF.ScopeChannel = Channel;
})(typeof globalThis !== "undefined" ? globalThis : this);
