/*
 * CircuitForge Studio — schematic editor and live view.
 *
 * Copyright (C) 2026 Robert Andrew Stillwell / Enlightec Ltd.
 * GPL-3.0-or-later.
 */
(function (root) {
  "use strict";
  var CF = root.CircuitForge;
  var doc = root.document;
  var GRID = 8;
  var STORE_KEY = "circuitforge.studio.autosave.v1";

  var THEMES = {
    dark: {
      bg: "#0f1419", grid: "rgba(255,255,255,0.07)", fg: "#c9d3de", text: "#e6edf3", body: "#18212b",
      accent: "#ffd23f", sel: "#4cc9f0", pos: [46, 204, 113], neg: [255, 71, 87], zero: [130, 140, 150],
      dot: "#ffe066", high: "#2fe26a", low: "#3a4652",
      scopeBg: "#0a0e12", scopeGrid: "rgba(120,200,160,0.14)", scopeAxis: "rgba(120,200,160,0.35)", scopeText: "#9fb3c8"
    },
    light: {
      bg: "#fbfcfd", grid: "rgba(0,0,0,0.08)", fg: "#26323d", text: "#111820", body: "#ffffff",
      accent: "#b35c00", sel: "#0077cc", pos: [0, 150, 70], neg: [210, 30, 50], zero: [120, 128, 136],
      dot: "#d98e04", high: "#14a84a", low: "#c4ccd4",
      scopeBg: "#ffffff", scopeGrid: "rgba(0,0,0,0.09)", scopeAxis: "rgba(0,0,0,0.3)", scopeText: "#334"
    }
  };

  function $(id) { return doc.getElementById(id); }
  function el(tag, attrs, children) {
    var e = doc.createElement(tag);
    if (attrs) for (var k in attrs) {
      if (k === "text") e.textContent = attrs[k];
      else if (k === "html") e.innerHTML = attrs[k];
      else if (k.substr(0, 2) === "on") e.addEventListener(k.substr(2), attrs[k]);
      else if (attrs[k] !== null && attrs[k] !== undefined) e.setAttribute(k, attrs[k]);
    }
    (children || []).forEach(function (ch) { if (ch) e.appendChild(typeof ch === "string" ? doc.createTextNode(ch) : ch); });
    return e;
  }
  function snap(v) { return Math.round(v / GRID) * GRID; }

  // ------------------------------------------------------------------
  // Renderer: what elements draw with
  // ------------------------------------------------------------------
  function Renderer(studio) { this.studio = studio; }
  Renderer.prototype.setup = function (ctx, theme) {
    this.ctx = ctx; this.theme = theme;
    this.fg = theme.fg; this.textColor = theme.text; this.bodyFill = theme.body; this.accent = theme.accent;
    this.logicHighColor = theme.high; this.logicLowColor = theme.low;
    this.iec = this.studio.settings.iec;
    this.showVolts = this.studio.settings.showVoltage;
    this.showDots = this.studio.settings.showCurrent;
    this.vrange = this.studio.vrange || 5;
    var scope = this.studio.scope;
    this.probeColor = function (e) { return scope.colorFor(e) || theme.accent; };
  };
  Renderer.prototype.color = function (v) {
    var t = this.theme;
    if (!this.showVolts || !this.studio.hasRun) return t.fg;
    var x = Math.max(-1, Math.min(1, (v || 0) / this.vrange));
    var a = t.zero, b = x >= 0 ? t.pos : t.neg, f = Math.abs(x);
    return "rgb(" + Math.round(a[0] + (b[0] - a[0]) * f) + "," + Math.round(a[1] + (b[1] - a[1]) * f) + "," + Math.round(a[2] + (b[2] - a[2]) * f) + ")";
  };
  Renderer.prototype.lead = function (x1, y1, x2, y2, v1, v2) {
    var c = this.ctx;
    if (v1 !== v2 && this.showVolts && this.studio.hasRun) {
      var g = c.createLinearGradient(x1, y1, x2, y2);
      g.addColorStop(0, this.color(v1)); g.addColorStop(1, this.color(v2));
      c.strokeStyle = g;
    } else c.strokeStyle = this.color(v1);
    c.lineWidth = 2.5; c.lineCap = "round";
    c.beginPath(); c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke();
  };
  Renderer.prototype.gradientStroke = function (a, b, v1, v2) {
    var c = this.ctx;
    if (this.showVolts && this.studio.hasRun) {
      var g = c.createLinearGradient(a.x, a.y, b.x, b.y);
      g.addColorStop(0, this.color(v1)); g.addColorStop(1, this.color(v2));
      c.strokeStyle = g;
    } else c.strokeStyle = this.fg;
  };
  Renderer.prototype.dots = function (x1, y1, x2, y2, pos) {
    if (!this.showDots || !this.studio.hasRun || !pos) return;
    var dx = x2 - x1, dy = y2 - y1, len = Math.sqrt(dx * dx + dy * dy);
    if (len < 1) return;
    var c = this.ctx, sp = 16, off = ((pos % sp) + sp) % sp;
    c.fillStyle = this.theme.dot;
    for (var d = off; d < len; d += sp) {
      c.beginPath(); c.arc(x1 + dx * d / len, y1 + dy * d / len, 2.4, 0, 7); c.fill();
    }
  };
  /** Current dots along a polyline: pts = [{x,y}, ...]. */
  Renderer.prototype.dotsPath = function (pts, pos) {
    if (!this.showDots || !this.studio.hasRun || !pos) return;
    var sp = 16, c = this.ctx, start = 0;
    c.fillStyle = this.theme.dot;
    for (var i = 0; i + 1 < pts.length; i++) {
      var a = pts[i], b = pts[i + 1], dx = b.x - a.x, dy = b.y - a.y, len = Math.sqrt(dx * dx + dy * dy);
      if (len < 0.5) continue;
      var off = (((pos - start) % sp) + sp) % sp;
      for (var d = off; d < len; d += sp) { c.beginPath(); c.arc(a.x + dx * d / len, a.y + dy * d / len, 2.4, 0, 7); c.fill(); }
      start += len;
    }
  };
  Renderer.prototype.dotAt = function (x, y) {
    var c = this.ctx; c.fillStyle = this.fg; c.beginPath(); c.arc(x, y, 2.5, 0, 7); c.fill();
  };
  Renderer.prototype.label = function (text, x, y, align) {
    if (!this.studio.settings.showValues) return;
    var c = this.ctx;
    c.font = "11px system-ui, -apple-system, Segoe UI, sans-serif";
    c.textAlign = align || "center"; c.textBaseline = "middle";
    c.fillStyle = this.textColor;
    c.fillText(text, x, y);
  };

  // ------------------------------------------------------------------
  // Studio
  // ------------------------------------------------------------------
  function Studio() {
    this.settings = {
      showVoltage: true, showCurrent: true, showValues: true, iec: false, grid: true, theme: "dark",
      speed: 1e-3, currentSpeed: 50, timeStep: 5e-6
    };
    try {
      var saved = JSON.parse(root.localStorage.getItem("circuitforge.studio.settings") || "{}");
      for (var k in saved) if (k in this.settings && k !== "speed" && k !== "timeStep") this.settings[k] = saved[k];
    } catch (e) { /* private mode */ }
    this.sim = new CF.Simulator();
    this.sim.maxTimeStep = this.settings.timeStep;
    this.selection = [];
    this.undoStack = []; this.redoStack = [];
    this.view = { x: 0, y: 0, scale: 1 };
    this.running = true;
    this.hasRun = false;
    this.mode = "select";
    this.placeType = null;
    this.drag = null;
    this.hover = null;
    this.clipboard = null;
    this.renderer = new Renderer(this);
    this.vrange = 5;
    this.lastFrame = 0;
    this.fps = 0;
  }

  Studio.prototype.init = function () {
    var self = this;
    this.canvas = $("cf-canvas");
    this.ctx = this.canvas.getContext("2d");
    this.scope = new CF.Scope($("cf-scope"), this.sim);
    this.buildPalette();
    this.bindToolbar();
    this.bindCanvas();
    this.bindKeys();
    this.applyTheme();
    var loaded = false;
    var hash = root.location && root.location.hash;
    if (hash && hash.indexOf("#example=") === 0) loaded = this.loadExample(decodeURIComponent(hash.substr(9)));
    if (!loaded) {
      try {
        var s = root.localStorage.getItem(STORE_KEY);
        if (s) { this.load(JSON.parse(s), true); loaded = this.sim.elements.length > 0; }
      } catch (e) { /* ignore broken autosave */ }
    }
    if (!loaded && CF.examples && CF.examples.length) this.loadExample(CF.examples[0].id);
    root.addEventListener("resize", function () { self.resize(); });
    this.resize();
    if (!loaded) this.fit();
    root.requestAnimationFrame(function f(ts) { self.frame(ts); root.requestAnimationFrame(f); });
    setInterval(function () { self.autosave(); }, 4000);
  };

  // ---------------- palette ----------------
  Studio.prototype.buildPalette = function () {
    var self = this, pal = $("cf-palette"), cats = {}, order = [];
    CF.elementOrder.forEach(function (t) {
      var C = CF.elements[t], cat = C.prototype.category || "Other";
      if (t === "wire") return;
      if (!cats[cat]) { cats[cat] = []; order.push(cat); }
      cats[cat].push(t);
    });
    var preferred = ["Basic", "Passive", "Sources", "Semiconductors", "Analog ICs", "Switches", "Outputs", "Meters", "Logic"];
    order.sort(function (a, b) { return preferred.indexOf(a) - preferred.indexOf(b); });
    pal.innerHTML = "";
    var search = el("input", { type: "search", id: "cf-search", placeholder: "Search parts\u2026", "aria-label": "Search parts" });
    pal.appendChild(search);
    var wireBtn = el("button", { "class": "cf-part cf-part-wire", "data-type": "wire", title: "Draw wires (W). Dragging from any pin also draws a wire." }, [this.icon("wire"), el("span", { text: "Wire" })]);
    wireBtn.addEventListener("click", function () { self.setMode(self.mode === "wire" ? "select" : "wire"); });
    pal.appendChild(wireBtn);
    order.forEach(function (cat) {
      var sec = el("section", { "class": "cf-cat" });
      sec.appendChild(el("h3", { text: cat }));
      var grid = el("div", { "class": "cf-cat-grid" });
      cats[cat].forEach(function (t) {
        var C = CF.elements[t];
        var b = el("button", { "class": "cf-part", "data-type": t, title: C.prototype.title + (C.prototype.hint ? " \u2014 " + C.prototype.hint : ""), draggable: "true" },
          [self.icon(t), el("span", { text: C.prototype.title })]);
        b.addEventListener("click", function () { self.setMode("place", t); });
        b.addEventListener("dragstart", function (ev) { ev.dataTransfer.setData("text/x-cf-part", t); self.setMode("place", t); });
        grid.appendChild(b);
      });
      sec.appendChild(grid);
      pal.appendChild(sec);
    });
    search.addEventListener("input", function () {
      var q = search.value.trim().toLowerCase();
      pal.querySelectorAll(".cf-part").forEach(function (b) {
        var t = b.getAttribute("data-type"), title = (CF.elements[t] ? CF.elements[t].prototype.title : t).toLowerCase();
        b.style.display = !q || title.indexOf(q) >= 0 || t.indexOf(q) >= 0 ? "" : "none";
      });
      pal.querySelectorAll(".cf-cat").forEach(function (s) {
        var any = Array.prototype.some.call(s.querySelectorAll(".cf-part"), function (b) { return b.style.display !== "none"; });
        s.style.display = any ? "" : "none";
      });
    });
  };

  /** Draw a small preview of a part type into a canvas icon. */
  Studio.prototype.icon = function (type) {
    var cv = el("canvas", { width: 96, height: 64, "class": "cf-icon" });
    var c = cv.getContext("2d"), theme = THEMES[this.settings.theme] || THEMES.dark;
    var e;
    try {
      e = CF.createElement(type === "wire" ? "wire" : type, 0, 0, 64, 0);
      if (e.postCount === 0) return el("span", { "class": "cf-icon cf-icon-text", text: "Aa" });
    } catch (err) { return cv; }
    var b = e.getBox ? e.getBox() : { x1: -8, y1: -8, x2: 72, y2: 8 };
    var w = b.x2 - b.x1, h = b.y2 - b.y1, s = Math.min(84 / w, 54 / h, 1.1);
    c.setTransform(s * 1, 0, 0, s * 1, 48 - (b.x1 + w / 2) * s, 32 - (b.y1 + h / 2) * s);
    var R = this.renderer, saved = this.hasRun, sv = this.settings.showValues;
    this.hasRun = false; this.settings.showValues = false;
    R.setup(c, theme);
    try { e.draw(R); } catch (err) { /* icon only */ }
    this.hasRun = saved; this.settings.showValues = sv;
    return cv;
  };

  Studio.prototype.setMode = function (mode, type) {
    this.mode = mode; this.placeType = type || null;
    doc.querySelectorAll(".cf-part").forEach(function (b) {
      var t = b.getAttribute("data-type");
      b.classList.toggle("active", (mode === "place" && t === type) || (mode === "wire" && t === "wire"));
    });
    this.canvas.style.cursor = mode === "select" ? "default" : "crosshair";
    this.status(mode === "place" ? "Click to drop a " + CF.elements[type].prototype.title.toLowerCase() + ", or drag to set its size and direction. Esc to stop."
      : mode === "wire" ? "Drag to draw a wire. Esc to stop." : "");
  };

  // ---------------- toolbar ----------------
  Studio.prototype.bindToolbar = function () {
    var self = this;
    var on = function (id, f) { var b = $(id); if (b) b.addEventListener("click", f); };
    on("cf-run", function () { self.toggleRun(); });
    on("cf-reset", function () { self.resetSim(); });
    on("cf-step", function () { self.running = false; self.updateRunButton(); self.stepOnce(); });
    on("cf-new", function () { if (!self.sim.elements.length || root.confirm("Start a new, empty circuit? Unsaved changes are lost.")) { self.pushUndo(); self.load({ elements: [] }); } });
    on("cf-open", function () { $("cf-file").click(); });
    on("cf-save", function () { self.download(JSON.stringify(self.serialize(), null, 1), self.fileName("json"), "application/json"); });
    on("cf-png", function () { self.exportPNG(); });
    on("cf-spice", function () { self.download(self.toSpice(), self.fileName("cir"), "text/plain"); });
    on("cf-undo", function () { self.undo(); });
    on("cf-redo", function () { self.redo(); });
    on("cf-fit", function () { self.fit(); });
    on("cf-delete", function () { self.deleteSelection(); });
    on("cf-rotate", function () { self.rotateSelection(); });
    on("cf-help", function () { $("cf-help-dialog").showModal(); });
    on("cf-help-close", function () { $("cf-help-dialog").close(); });
    on("cf-theme", function () { self.settings.theme = self.settings.theme === "dark" ? "light" : "dark"; self.applyTheme(); self.saveSettings(); self.buildPalette(); });
    $("cf-file").addEventListener("change", function (ev) {
      var f = ev.target.files[0]; if (!f) return;
      var r = new FileReader();
      r.onload = function () {
        try { self.pushUndo(); self.load(JSON.parse(r.result)); self.fit(); self.status("Opened " + f.name + "."); }
        catch (e) { self.showError("That file isn't a CircuitForge Studio circuit (" + e.message + ")."); }
      };
      r.readAsText(f);
      ev.target.value = "";
    });
    var ex = $("cf-examples");
    if (ex && CF.examples) {
      var groups = {};
      CF.examples.forEach(function (x) {
        var g = groups[x.group] || (groups[x.group] = el("optgroup", { label: x.group }));
        g.appendChild(el("option", { value: x.id, text: x.name }));
      });
      Object.keys(groups).forEach(function (k) { ex.appendChild(groups[k]); });
      ex.addEventListener("change", function () { if (ex.value) { self.pushUndo(); self.loadExample(ex.value); } ex.value = ""; });
    }
    var speed = $("cf-speed");
    speed.addEventListener("input", function () { self.settings.speed = Math.pow(10, Number(speed.value)); self.showSpeed(); });
    var cur = $("cf-curspeed");
    cur.addEventListener("input", function () { self.settings.currentSpeed = Number(cur.value); });
    ["showVoltage", "showCurrent", "showValues", "iec"].forEach(function (k) {
      var cb = $("cf-opt-" + k); if (!cb) return;
      cb.checked = !!self.settings[k];
      cb.addEventListener("change", function () { self.settings[k] = cb.checked; self.saveSettings(); });
    });
    var ts = $("cf-timestep");
    ts.addEventListener("change", function () {
      try {
        var v = CF.parseValue(ts.value);
        if (!(v > 0)) throw new Error("must be positive");
        self.settings.timeStep = v; self.sim.maxTimeStep = v; self.sim.timeStep = v; self.sim.restamp();
        ts.value = CF.formatValue(v, "s");
      } catch (e) { ts.value = CF.formatValue(self.settings.timeStep, "s"); }
    });
    var tdiv = $("cf-tdiv");
    tdiv.addEventListener("change", function () {
      try { var v = CF.parseValue(tdiv.value); if (v > 0) { self.scope.timePerDiv = v; self.scope.clear(); } } catch (e) { /* keep */ }
      tdiv.value = CF.formatValue(self.scope.timePerDiv, "s");
    });
    $("cf-scope-clear").addEventListener("click", function () { self.scope.channels = []; self.renderInspector(); });
  };

  Studio.prototype.showSpeed = function () {
    var s = this.settings.speed;
    $("cf-speed-label").textContent = CF.formatValue(s, "s") + " per second";
    $("cf-speed").value = String(Math.log10(s));
  };

  Studio.prototype.toggleRun = function () {
    this.running = !this.running;
    if (this.running && this.sim.error) this.resetSim();
    this.updateRunButton();
  };
  Studio.prototype.updateRunButton = function () {
    var b = $("cf-run");
    b.textContent = this.running ? "\u275a\u275a Pause" : "\u25b6 Run";
    b.classList.toggle("running", this.running);
  };
  Studio.prototype.resetSim = function () {
    this.sim.reset();
    this.scope.clear();
    this.hideError();
    this.hasRun = false;
  };
  Studio.prototype.stepOnce = function () {
    if (!this.sim.step()) this.reportSimError();
    this.sim.calcWireCurrents();
    this.hasRun = true;
  };

  // ---------------- canvas input ----------------
  Studio.prototype.toWorld = function (ev) {
    var r = this.canvas.getBoundingClientRect();
    return { x: (ev.clientX - r.left - this.view.x) / this.view.scale, y: (ev.clientY - r.top - this.view.y) / this.view.scale };
  };

  Studio.prototype.hitTest = function (p) {
    var els = this.sim.elements, best = null, bestD = 8 / this.view.scale + 4;
    for (var i = els.length - 1; i >= 0; i--) {
      var e = els[i], d = e.distanceTo(p.x, p.y);
      if (e.type === "wire") d += 1; // prefer parts over wires on top of them
      if (d < bestD) { bestD = d; best = e; }
    }
    return best;
  };
  Studio.prototype.postAt = function (p) {
    var els = this.sim.elements, r = 7 / this.view.scale + 2;
    for (var i = els.length - 1; i >= 0; i--) {
      var ps = els[i].getPosts();
      for (var j = 0; j < ps.length; j++) if (Math.abs(ps[j].x - p.x) <= r && Math.abs(ps[j].y - p.y) <= r) return { el: els[i], idx: j, x: ps[j].x, y: ps[j].y };
    }
    return null;
  };

  Studio.prototype.bindCanvas = function () {
    var self = this, cv = this.canvas;
    cv.addEventListener("contextmenu", function (ev) { ev.preventDefault(); });
    cv.addEventListener("pointerdown", function (ev) { cv.setPointerCapture(ev.pointerId); self.onDown(ev); });
    cv.addEventListener("pointermove", function (ev) { self.onMove(ev); });
    cv.addEventListener("pointerup", function (ev) { self.onUp(ev); });
    cv.addEventListener("pointerleave", function () { self.hover = null; self.hideTip(); });
    cv.addEventListener("dblclick", function (ev) {
      var e = self.hitTest(self.toWorld(ev));
      if (e) { self.selection = [e]; self.renderInspector(); var f = doc.querySelector("#cf-inspector input, #cf-inspector select"); if (f) f.focus(); }
    });
    cv.addEventListener("wheel", function (ev) {
      ev.preventDefault();
      var p = self.toWorld(ev), e = self.hitTest(p);
      if (e && e.onWheel && !ev.ctrlKey) {
        var r = e.onWheel(ev.deltaY < 0 ? 1 : -1);
        if (r === "restamp") self.sim.restamp(); else if (r === "analyze") self.sim.invalidate();
        self.renderInspector();
        return;
      }
      var f = Math.exp(-ev.deltaY * (ev.deltaMode === 1 ? 0.05 : 0.0015));
      self.zoomAt(ev, f);
    }, { passive: false });
    cv.addEventListener("dragover", function (ev) { ev.preventDefault(); });
    cv.addEventListener("drop", function (ev) {
      ev.preventDefault();
      var t = ev.dataTransfer.getData("text/x-cf-part");
      if (t && CF.elements[t]) { var p = self.toWorld(ev); self.placeAt(t, snap(p.x), snap(p.y)); }
    });
  };

  Studio.prototype.zoomAt = function (ev, f) {
    var r = this.canvas.getBoundingClientRect(), mx = ev.clientX - r.left, my = ev.clientY - r.top;
    var ns = Math.max(0.2, Math.min(5, this.view.scale * f));
    f = ns / this.view.scale;
    this.view.x = mx - (mx - this.view.x) * f;
    this.view.y = my - (my - this.view.y) * f;
    this.view.scale = ns;
  };

  Studio.prototype.onDown = function (ev) {
    var p = this.toWorld(ev), sp = { x: snap(p.x), y: snap(p.y) };
    this.hideTip();
    if (ev.button === 1 || ev.button === 2 || (ev.button === 0 && this.spaceDown)) {
      this.drag = { kind: "pan", sx: ev.clientX, sy: ev.clientY, vx: this.view.x, vy: this.view.y };
      return;
    }
    if (this.mode === "place") { this.drag = { kind: "place", x1: sp.x, y1: sp.y, x2: sp.x, y2: sp.y }; return; }
    if (this.mode === "wire") { this.drag = { kind: "wire", x1: sp.x, y1: sp.y, x2: sp.x, y2: sp.y }; return; }
    var hit = this.hitTest(p);
    // momentary buttons respond to press/release
    if (hit && hit.onPress && !ev.shiftKey) {
      var r = hit.onPress(); this.afterInteract(r);
      this.drag = { kind: "press", el: hit, start: sp, moved: false, startPoint: p };
      return;
    }
    // drag a selected two-terminal part's end to stretch it
    if (this.selection.length === 1 && hit === this.selection[0] && hit.getPosts().length === 2 && !hit.chip) {
      var e = hit, r2 = 7 / this.view.scale + 2;
      if (Math.abs(p.x - e.x1) < r2 && Math.abs(p.y - e.y1) < r2) { this.pushUndo(); this.drag = { kind: "end", el: e, end: 1 }; return; }
      if (Math.abs(p.x - e.x2) < r2 && Math.abs(p.y - e.y2) < r2) { this.pushUndo(); this.drag = { kind: "end", el: e, end: 2 }; return; }
    }
    var post = this.postAt(p);
    if (post && (!hit || hit.type === "wire" || hit.distanceTo(p.x, p.y) > 3 || post.el === hit)) {
      // start a wire from a pin, unless the user grabbed the part body
      var bodyHit = hit && hit !== post.el && hit.type !== "wire" && hit.distanceTo(p.x, p.y) === 0;
      if (!bodyHit) { this.drag = { kind: "wire", x1: post.x, y1: post.y, x2: post.x, y2: post.y, fromPost: true, hit: hit, start: sp }; return; }
    }
    if (hit) {
      if (ev.shiftKey) {
        var i = this.selection.indexOf(hit);
        if (i >= 0) this.selection.splice(i, 1); else this.selection.push(hit);
      } else if (this.selection.indexOf(hit) < 0) this.selection = [hit];
      this.renderInspector();
      this.drag = { kind: "move", start: sp, last: sp, moved: false, el: hit };
      return;
    }
    if (!ev.shiftKey) { this.selection = []; this.renderInspector(); }
    this.drag = { kind: "box", x1: p.x, y1: p.y, x2: p.x, y2: p.y };
  };

  Studio.prototype.onMove = function (ev) {
    var p = this.toWorld(ev), sp = { x: snap(p.x), y: snap(p.y) }, d = this.drag;
    this.mouse = p;
    if (!d) {
      var h = this.hitTest(p);
      if (h !== this.hover) { this.hover = h; this.hoverSince = Date.now(); }
      this.tipPos = { x: ev.clientX, y: ev.clientY };
      this.canvas.style.cursor = this.mode !== "select" ? "crosshair" : (this.postAt(p) ? "crosshair" : h ? (h.onClick || h.onPress ? "pointer" : "move") : "default");
      return;
    }
    if (d.kind === "pan") { this.view.x = d.vx + ev.clientX - d.sx; this.view.y = d.vy + ev.clientY - d.sy; return; }
    if (d.kind === "place" || d.kind === "wire") { d.x2 = sp.x; d.y2 = sp.y; return; }
    if (d.kind === "box") { d.x2 = p.x; d.y2 = p.y; return; }
    if (d.kind === "end") {
      var e = d.el;
      if (d.end === 1) { e.x1 = sp.x; e.y1 = sp.y; } else { e.x2 = sp.x; e.y2 = sp.y; }
      if (e.x1 === e.x2 && e.y1 === e.y2) { if (d.end === 1) e.x1 -= GRID; else e.x2 += GRID; }
      this.sim.invalidate();
      return;
    }
    if (d.kind === "press") { if (Math.abs(p.x - d.startPoint.x) + Math.abs(p.y - d.startPoint.y) > 6) d.moved = true; return; }
    if (d.kind === "move") {
      var dx = sp.x - d.last.x, dy = sp.y - d.last.y;
      if (dx || dy) {
        if (!d.moved) { this.pushUndo(); d.moved = true; }
        this.selection.forEach(function (e2) { e2.move(dx, dy); });
        d.last = sp;
        this.sim.invalidate();
      }
    }
  };

  Studio.prototype.onUp = function (ev) {
    var d = this.drag; this.drag = null;
    if (!d) return;
    if (d.kind === "press") {
      var r = d.el.onRelease ? d.el.onRelease() : null; this.afterInteract(r);
      if (!d.moved) { this.selection = [d.el]; this.renderInspector(); }
      return;
    }
    if (d.kind === "place") {
      if (d.x1 === d.x2 && d.y1 === d.y2) this.placeAt(this.placeType, d.x1, d.y1);
      else this.placeAt(this.placeType, d.x1, d.y1, d.x2, d.y2);
      if (!ev.shiftKey) this.setMode("select");
      return;
    }
    if (d.kind === "wire") {
      if (d.x1 !== d.x2 || d.y1 !== d.y2) this.addWire(d.x1, d.y1, d.x2, d.y2);
      else if (d.fromPost && d.hit) {
        // a click on a pin without dragging selects / toggles the part
        this.clickPart(d.hit);
      }
      return;
    }
    if (d.kind === "move" && !d.moved) { this.clickPart(d.el); return; }
    if (d.kind === "box") {
      var x1 = Math.min(d.x1, d.x2), x2 = Math.max(d.x1, d.x2), y1 = Math.min(d.y1, d.y2), y2 = Math.max(d.y1, d.y2);
      if (x2 - x1 < 3 && y2 - y1 < 3) return;
      var sel = ev.shiftKey ? this.selection.slice() : [];
      this.sim.elements.forEach(function (e) {
        var b = e.getBox();
        if (b.x1 >= x1 - 4 && b.x2 <= x2 + 4 && b.y1 >= y1 - 4 && b.y2 <= y2 + 4 && sel.indexOf(e) < 0) sel.push(e);
      });
      this.selection = sel;
      this.renderInspector();
    }
  };

  Studio.prototype.clickPart = function (e) {
    if (e.onClick) { var r = e.onClick(); this.afterInteract(r); }
    this.selection = [e];
    this.renderInspector();
  };
  Studio.prototype.afterInteract = function (r) {
    if (r === "restamp") this.sim.restamp();
    else if (r === "analyze") this.sim.invalidate();
  };

  Studio.prototype.nextId = function (prefix) {
    if (!prefix) return "";
    var used = {}, n = 1;
    this.sim.elements.forEach(function (e) { if (e.id) used[e.id] = true; });
    while (used[prefix + n]) n++;
    return prefix + n;
  };

  Studio.prototype.placeAt = function (type, x1, y1, x2, y2) {
    var C = CF.elements[type];
    if (!C) return null;
    if (x2 === undefined) { var L = C.prototype.defaultLength || (C.prototype.postCount === 3 && !C.prototype.nIn ? 32 : 64); x2 = x1 + L; y2 = y1; }
    this.pushUndo();
    var e = CF.createElement(type, x1, y1, x2, y2);
    e.id = this.nextId(e.prefix);
    this.sim.add(e);
    if (type === "probe") this.scope.add(e, "v");
    this.selection = [e];
    this.renderInspector();
    return e;
  };

  Studio.prototype.addWire = function (x1, y1, x2, y2) {
    this.pushUndo();
    var added = [];
    if (x1 !== x2 && y1 !== y2) {
      // an L-shaped route: horizontal first, then vertical
      added.push(CF.createElement("wire", x1, y1, x2, y1));
      added.push(CF.createElement("wire", x2, y1, x2, y2));
    } else added.push(CF.createElement("wire", x1, y1, x2, y2));
    var self = this;
    added.forEach(function (w) { self.sim.elements.push(w); });
    this.sim.invalidate();
    this.selection = added;
    this.renderInspector();
  };

  // ---------------- keys ----------------
  Studio.prototype.bindKeys = function () {
    var self = this;
    doc.addEventListener("keydown", function (ev) {
      var tag = (ev.target && ev.target.tagName) || "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
      var k = ev.key, mod = ev.ctrlKey || ev.metaKey;
      if (k === " ") { self.spaceDown = true; if (!self.drag) { ev.preventDefault(); } return; }
      if (mod && (k === "z" || k === "Z")) { ev.preventDefault(); if (ev.shiftKey) self.redo(); else self.undo(); return; }
      if (mod && (k === "y" || k === "Y")) { ev.preventDefault(); self.redo(); return; }
      if (mod && (k === "c" || k === "C")) { self.copy(); return; }
      if (mod && (k === "x" || k === "X")) { self.copy(); self.deleteSelection(); return; }
      if (mod && (k === "v" || k === "V")) { self.paste(); return; }
      if (mod && (k === "a" || k === "A")) { ev.preventDefault(); self.selection = self.sim.elements.slice(); self.renderInspector(); return; }
      if (mod && (k === "s" || k === "S")) { ev.preventDefault(); $("cf-save").click(); return; }
      if (mod) return;
      if (k === "Delete" || k === "Backspace") { ev.preventDefault(); self.deleteSelection(); return; }
      if (k === "Escape") { self.setMode("select"); self.drag = null; self.selection = []; self.renderInspector(); return; }
      if (k === "r" || k === "R") { self.rotateSelection(); return; }
      if (k === "f" || k === "F") { self.flipSelection(); return; }
      if (k === "w" || k === "W") { self.setMode(self.mode === "wire" ? "select" : "wire"); return; }
      if (k === "p" || k === "P") { self.toggleRun(); return; }
      if (k === "0") { self.fit(); return; }
      if (k === "+" || k === "=") { self.zoomCenter(1.2); return; }
      if (k === "-") { self.zoomCenter(1 / 1.2); return; }
      var hot = { "1": "resistor", "2": "capacitor", "3": "inductor", "4": "dcvoltage", "5": "ground", "6": "diode", "7": "npn", "8": "opamp", "9": "led" };
      if (hot[k]) self.setMode("place", hot[k]);
    });
    doc.addEventListener("keyup", function (ev) { if (ev.key === " ") self.spaceDown = false; });
  };

  Studio.prototype.zoomCenter = function (f) {
    var r = this.canvas.getBoundingClientRect();
    this.zoomAt({ clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 }, f);
  };

  Studio.prototype.deleteSelection = function () {
    if (!this.selection.length) return;
    this.pushUndo();
    var sel = this.selection;
    this.sim.setElements(this.sim.elements.filter(function (e) { return sel.indexOf(e) < 0; }));
    this.scope.prune(this.sim.elements);
    this.selection = [];
    this.renderInspector();
  };
  Studio.prototype.rotateSelection = function () {
    if (!this.selection.length) return;
    this.pushUndo();
    if (this.selection.length === 1) this.selection[0].rotate();
    else {
      // rotate the group 90° about its centre
      var b = this.selectionBox(), cx = snap((b.x1 + b.x2) / 2), cy = snap((b.y1 + b.y2) / 2);
      this.selection.forEach(function (e) {
        var r = function (x, y) { return [cx - (y - cy), cy + (x - cx)]; };
        var a = r(e.x1, e.y1), c = r(e.x2, e.y2);
        e.x1 = a[0]; e.y1 = a[1]; e.x2 = c[0]; e.y2 = c[1];
      });
    }
    this.sim.invalidate();
  };
  Studio.prototype.flipSelection = function () {
    if (!this.selection.length) return;
    this.pushUndo();
    this.selection.forEach(function (e) { e.flip(); });
    this.sim.invalidate();
  };
  Studio.prototype.selectionBox = function () {
    var b = { x1: Infinity, y1: Infinity, x2: -Infinity, y2: -Infinity };
    this.selection.forEach(function (e) { var q = e.getBox(); b.x1 = Math.min(b.x1, q.x1); b.y1 = Math.min(b.y1, q.y1); b.x2 = Math.max(b.x2, q.x2); b.y2 = Math.max(b.y2, q.y2); });
    return b;
  };
  Studio.prototype.copy = function () {
    if (!this.selection.length) return;
    this.clipboard = this.selection.map(function (e) { return e.serialize(); });
    try { root.navigator.clipboard.writeText(JSON.stringify({ format: "circuitforge-studio", version: 1, elements: this.clipboard })); } catch (e) { /* optional */ }
  };
  Studio.prototype.paste = function () {
    if (!this.clipboard) return;
    this.pushUndo();
    var self = this, added = [];
    this.clipboard.forEach(function (o) {
      var e = CF.elementFromJSON(o);
      e.move(32, 32);
      if (e.prefix) e.id = self.nextId(e.prefix);
      self.sim.elements.push(e); added.push(e);
    });
    this.clipboard = added.map(function (e) { return e.serialize(); });
    this.sim.invalidate();
    this.selection = added;
    this.renderInspector();
  };

  // ---------------- undo ----------------
  Studio.prototype.snapshot = function () { return JSON.stringify(this.serialize()); };
  Studio.prototype.pushUndo = function () {
    this.undoStack.push(this.snapshot());
    if (this.undoStack.length > 200) this.undoStack.shift();
    this.redoStack = [];
  };
  Studio.prototype.undo = function () {
    if (!this.undoStack.length) return;
    this.redoStack.push(this.snapshot());
    this.load(JSON.parse(this.undoStack.pop()), true);
  };
  Studio.prototype.redo = function () {
    if (!this.redoStack.length) return;
    this.undoStack.push(this.snapshot());
    this.load(JSON.parse(this.redoStack.pop()), true);
  };

  // ---------------- file format ----------------
  Studio.prototype.serialize = function () {
    var els = this.sim.elements;
    return {
      format: "circuitforge-studio", version: 1,
      name: this.circuitName || "Untitled circuit",
      settings: { timeStep: this.settings.timeStep, speed: this.settings.speed, method: this.sim.method, timePerDiv: this.scope.timePerDiv },
      elements: els.map(function (e) { return e.serialize(); }),
      scopes: this.scope.channels.map(function (c) { return { element: els.indexOf(c.el), quantity: c.quantity }; })
    };
  };

  Studio.prototype.load = function (data, keepView) {
    if (data.format && data.format !== "circuitforge-studio") throw new Error("unknown format " + data.format);
    var list = (data.elements || []).map(CF.elementFromJSON);
    var s = data.settings || {};
    this.circuitName = data.name || "Untitled circuit";
    if (s.timeStep) this.settings.timeStep = Number(s.timeStep);
    if (s.speed) this.settings.speed = Number(s.speed);
    this.sim.method = s.method || "trap";
    this.sim.maxTimeStep = this.sim.timeStep = this.settings.timeStep;
    this.sim.setElements(list);
    this.sim.reset();
    this.scope.channels = [];
    if (s.timePerDiv) this.scope.timePerDiv = Number(s.timePerDiv);
    var self = this;
    (data.scopes || []).forEach(function (c) { if (list[c.element]) self.scope.add(list[c.element], c.quantity); });
    list.forEach(function (e) { if (e.type === "probe") self.scope.add(e, "v"); });
    this.scope.clear();
    this.selection = [];
    this.hover = null; this.hideTip();
    this.hasRun = false;
    this.hideError();
    $("cf-title").textContent = this.circuitName;
    $("cf-timestep").value = CF.formatValue(this.settings.timeStep, "s");
    $("cf-tdiv").value = CF.formatValue(this.scope.timePerDiv, "s");
    this.showSpeed();
    this.renderInspector();
    if (!keepView) this.fit();
  };

  Studio.prototype.loadExample = function (id) {
    var ex = (CF.examples || []).filter(function (x) { return x.id === id; })[0];
    if (!ex) return false;
    this.load(JSON.parse(JSON.stringify(ex.circuit)));
    this.circuitName = ex.name;
    $("cf-title").textContent = ex.name;
    this.status(ex.description || "");
    this.running = true; this.updateRunButton();
    return true;
  };

  Studio.prototype.autosave = function () {
    try { root.localStorage.setItem(STORE_KEY, this.snapshot()); } catch (e) { /* quota or private mode */ }
  };
  Studio.prototype.saveSettings = function () {
    try { root.localStorage.setItem("circuitforge.studio.settings", JSON.stringify(this.settings)); } catch (e) { /* ignore */ }
  };
  Studio.prototype.fileName = function (ext) {
    return (this.circuitName || "circuit").replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").toLowerCase() + "." + ext;
  };
  Studio.prototype.download = function (text, name, mime) {
    var a = el("a", { href: URL.createObjectURL(new Blob([text], { type: mime })), download: name });
    doc.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  };
  Studio.prototype.exportPNG = function () {
    var self = this;
    this.canvas.toBlob(function (b) {
      var a = el("a", { href: URL.createObjectURL(b), download: self.fileName("png") });
      doc.body.appendChild(a); a.click(); setTimeout(function () { a.remove(); }, 1000);
    });
  };

  /** Export a SPICE netlist of the parts SPICE knows about. */
  Studio.prototype.toSpice = function () {
    return CF.toSpice(this.sim, this.circuitName);
  };

  // ---------------- view ----------------
  Studio.prototype.resize = function () {
    var cv = this.canvas, dpr = root.devicePixelRatio || 1;
    cv.width = Math.round(cv.clientWidth * dpr); cv.height = Math.round(cv.clientHeight * dpr);
  };
  Studio.prototype.fit = function () {
    var els = this.sim.elements, cv = this.canvas;
    if (!els.length) { this.view = { x: cv.clientWidth / 2, y: cv.clientHeight / 2, scale: 1.5 }; return; }
    var b = { x1: Infinity, y1: Infinity, x2: -Infinity, y2: -Infinity };
    els.forEach(function (e) { var q = e.getBox(); b.x1 = Math.min(b.x1, q.x1); b.y1 = Math.min(b.y1, q.y1); b.x2 = Math.max(b.x2, q.x2); b.y2 = Math.max(b.y2, q.y2); });
    // leave room for value labels that sit beside parts
    b.x1 -= 72; b.x2 += 72; b.y1 -= 16; b.y2 += 16;
    var W = cv.clientWidth || 800, H = cv.clientHeight || 500, pad = 30;
    var s = Math.min((W - pad * 2) / Math.max(b.x2 - b.x1, 50), (H - pad * 2) / Math.max(b.y2 - b.y1, 50), 1.8);
    s = Math.max(0.3, s);
    this.view = { scale: s, x: W / 2 - (b.x1 + b.x2) / 2 * s, y: H / 2 - (b.y1 + b.y2) / 2 * s };
  };

  Studio.prototype.applyTheme = function () {
    doc.documentElement.setAttribute("data-theme", this.settings.theme);
  };

  // ---------------- simulation loop ----------------
  Studio.prototype.frame = function (ts) {
    var dtWall = this.lastFrame ? Math.min(0.1, (ts - this.lastFrame) / 1000) : 0.016;
    this.lastFrame = ts;
    if (this.running && this.sim.elements.length) {
      var before = this.sim.t;
      var steps = this.sim.runWall(this.settings.speed * dtWall, 24);
      if (this.sim.error) { this.running = false; this.updateRunButton(); this.reportSimError(); }
      else if (steps > 0) { this.hasRun = true; if (this.errorShown) this.hideError(); }
      var simDt = this.sim.t - before;
      // current dots move at a speed that looks the same at any sim speed
      var k = this.settings.currentSpeed * (simDt > 0 ? dtWall * 2000 : 0);
      var vmax = 0.5;
      for (var i = 0; i < this.sim.elements.length; i++) {
        var e = this.sim.elements[i];
        if (e.advanceDots) e.advanceDots(k);
        else e.curcount = ((e.curcount || 0) + this.dotSpeed(e.current) * k) % 1e6;
        if (e.volts) for (var j = 0; j < e.volts.length; j++) { var a = Math.abs(e.volts[j]); if (a > vmax && isFinite(a)) vmax = a; }
      }
      // ease the colour range toward the largest voltage in the circuit
      this.vrange += (vmax - this.vrange) * 0.08;
    }
    this.draw();
    this.scope.draw(THEMES[this.settings.theme]);
    this.updateStatus(dtWall);
    if (this.hover && Date.now() - (this.hoverSince || 0) > 350 && !this.drag) this.showTip(this.hover);
    if (this.selection.length === 1 && (this.inspectTick = (this.inspectTick || 0) + 1) % 10 === 0) this.updateReadings();
  };

  /** Map a current to dot speed, compressing the huge range on a log scale. */
  Studio.prototype.dotSpeed = function (i) {
    if (!i || !isFinite(i)) return 0;
    var a = Math.abs(i);
    if (a < 1e-9) return 0;
    var s = Math.max(0, Math.log10(a) + 9) / 9;   // 1 nA -> 0, 1 A -> 1
    return (i > 0 ? 1 : -1) * Math.min(1.4, s) * 0.02;
  };

  Studio.prototype.reportSimError = function () {
    var err = this.sim.error;
    if (!err) return;
    this.showError(err.message);
    if (err.element) this.selection = [err.element];
  };
  Studio.prototype.showError = function (msg) {
    var b = $("cf-error"); b.textContent = msg; b.hidden = false; this.errorShown = true;
  };
  Studio.prototype.hideError = function () { var b = $("cf-error"); if (b) b.hidden = true; this.errorShown = false; };
  Studio.prototype.status = function (msg) { var s = $("cf-hint"); if (s) s.textContent = msg || ""; };
  Studio.prototype.updateStatus = function (dtWall) {
    this.fps = this.fps * 0.9 + (dtWall > 0 ? 1 / dtWall : 60) * 0.1;
    var st = $("cf-simtime");
    if (st && (this.statusTick = (this.statusTick || 0) + 1) % 6 === 0) {
      var w = this.sim.warnings && this.sim.warnings.length ? "  \u26a0 " + this.sim.warnings[0] : "";
      st.textContent = "t = " + CF.formatValue(this.sim.t, "s") + "   \u0394t = " + CF.formatValue(this.sim.timeStep, "s") +
        "   " + this.sim.elements.length + " parts" + (this.sim.nodeCount ? ", " + this.sim.nodeCount + " nodes" : "") + w;
    }
  };

  Studio.prototype.draw = function () {
    var cv = this.canvas, c = this.ctx, dpr = root.devicePixelRatio || 1, theme = THEMES[this.settings.theme];
    var W = cv.clientWidth, H = cv.clientHeight;
    if (cv.width !== Math.round(W * dpr)) this.resize();
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.fillStyle = theme.bg; c.fillRect(0, 0, W, H);
    var v = this.view;
    if (this.settings.grid) {
      var step = 16 * v.scale;
      if (step >= 6) {
        c.fillStyle = theme.grid;
        var ox = ((v.x % step) + step) % step, oy = ((v.y % step) + step) % step, r = Math.max(0.8, v.scale * 0.9);
        for (var gx = ox; gx < W; gx += step) for (var gy = oy; gy < H; gy += step) c.fillRect(gx - r / 2, gy - r / 2, r, r);
      }
    }
    c.setTransform(dpr * v.scale, 0, 0, dpr * v.scale, dpr * v.x, dpr * v.y);
    var R = this.renderer; R.setup(c, theme);
    var els = this.sim.elements, i, e;
    // selection halo
    c.save();
    for (i = 0; i < this.selection.length; i++) {
      var b = this.selection[i].getBox();
      c.strokeStyle = theme.sel; c.lineWidth = 1.5 / v.scale; c.setLineDash([4 / v.scale, 3 / v.scale]);
      c.strokeRect(b.x1, b.y1, b.x2 - b.x1, b.y2 - b.y1);
    }
    c.restore();
    for (i = 0; i < els.length; i++) {
      e = els[i];
      c.save();
      try { e.draw(R); if (e.drawDots && R.showDots) e.drawDots(R); }
      catch (err) { /* keep drawing the rest */ }
      c.restore();
    }
    // posts: solder dots where 3+ posts meet, open circles on unconnected pins
    var counts = this.sim.postCountAt || {};
    for (i = 0; i < els.length; i++) {
      var ps = els[i].getPosts();
      for (var j = 0; j < ps.length; j++) {
        var key = ps[j].x + "," + ps[j].y, n = counts[key] || 0;
        if (n >= 3) { c.fillStyle = R.color(els[i].volts[j]); c.beginPath(); c.arc(ps[j].x, ps[j].y, 3.6, 0, 7); c.fill(); }
        else if (n === 1 && els[i].getPosts().length > 0 && !(els[i].isGround) && els[i].type !== "label" && els[i].type !== "rail" && els[i].type !== "logicin" && els[i].type !== "logicout" && els[i].type !== "probe" && els[i].type !== "clock") {
          c.strokeStyle = "#ff4757"; c.lineWidth = 1.5; c.beginPath(); c.arc(ps[j].x, ps[j].y, 3.5, 0, 7); c.stroke();
        }
      }
    }
    // in-progress gestures
    var d = this.drag;
    if (d && (d.kind === "wire")) {
      c.strokeStyle = theme.sel; c.lineWidth = 2.5; c.beginPath(); c.moveTo(d.x1, d.y1);
      if (d.x1 !== d.x2 && d.y1 !== d.y2) c.lineTo(d.x2, d.y1);
      c.lineTo(d.x2, d.y2); c.stroke();
    }
    if (d && d.kind === "place" && this.placeType) {
      try {
        var ghost = CF.createElement(this.placeType, d.x1, d.y1, d.x1 === d.x2 && d.y1 === d.y2 ? undefined : d.x2, d.y2);
        c.globalAlpha = 0.6; ghost.draw(R); c.globalAlpha = 1;
      } catch (err) { /* ignore */ }
    }
    if (!d && this.mode === "place" && this.mouse && this.placeType) {
      try {
        var gx2 = snap(this.mouse.x), gy2 = snap(this.mouse.y);
        var g2 = CF.createElement(this.placeType, gx2, gy2);
        c.globalAlpha = 0.35; g2.draw(R); c.globalAlpha = 1;
      } catch (err) { /* ignore */ }
    }
    if (d && d.kind === "box") {
      c.fillStyle = "rgba(76,201,240,0.08)"; c.strokeStyle = theme.sel; c.lineWidth = 1 / v.scale;
      c.fillRect(d.x1, d.y1, d.x2 - d.x1, d.y2 - d.y1); c.strokeRect(d.x1, d.y1, d.x2 - d.x1, d.y2 - d.y1);
    }
    if (!els.length) {
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.fillStyle = theme.fg; c.font = "15px system-ui, sans-serif"; c.textAlign = "center";
      c.fillText("Pick a part on the left and click here to place it, or open an example.", W / 2, H / 2);
    }
  };

  // ---------------- tooltip ----------------
  Studio.prototype.showTip = function (e) {
    var tip = $("cf-tip");
    if (!tip || !this.tipPos) return;
    var info;
    try { info = e.getInfo(); } catch (err) { info = [e.title]; }
    tip.innerHTML = "";
    info.forEach(function (line, i) { tip.appendChild(el(i ? "div" : "strong", { text: line })); });
    tip.hidden = false;
    var r = this.canvas.getBoundingClientRect();
    tip.style.left = Math.min(this.tipPos.x - r.left + 16, r.width - 230) + "px";
    tip.style.top = Math.min(this.tipPos.y - r.top + 16, r.height - 140) + "px";
  };
  Studio.prototype.hideTip = function () { var t = $("cf-tip"); if (t) t.hidden = true; };

  // ---------------- inspector ----------------
  Studio.prototype.renderInspector = function () {
    var box = $("cf-inspector"), self = this;
    if (!box) return;
    box.innerHTML = "";
    var sel = this.selection;
    if (!sel.length) {
      box.appendChild(el("h2", { text: "Circuit" }));
      box.appendChild(el("p", { "class": "cf-muted", text: "Select a part to see its values and settings. Hover over any part for live readings." }));
      var nm = el("input", { type: "text", value: this.circuitName || "" });
      nm.addEventListener("change", function () { self.circuitName = nm.value; $("cf-title").textContent = nm.value; });
      box.appendChild(el("label", { "class": "cf-field" }, [el("span", { text: "Name" }), nm]));
      var meth = el("select", {}, [el("option", { value: "trap", text: "Trapezoidal (accurate)" }), el("option", { value: "euler", text: "Backward Euler (damped)" })]);
      meth.value = this.sim.method;
      meth.addEventListener("change", function () { self.sim.method = meth.value; self.sim.restamp(); });
      box.appendChild(el("label", { "class": "cf-field" }, [el("span", { text: "Integration" }), meth]));
      box.appendChild(el("div", { "class": "cf-readings", id: "cf-readings" }));
      return;
    }
    if (sel.length > 1) {
      box.appendChild(el("h2", { text: sel.length + " parts selected" }));
      box.appendChild(el("p", { "class": "cf-muted", text: "R rotates the group, Delete removes it, Ctrl+C copies it." }));
      return;
    }
    var e = sel[0];
    box.appendChild(el("h2", {}, [e.title + " ", el("span", { "class": "cf-id", text: e.id || "" })]));
    if (e.prefix) {
      var idIn = el("input", { type: "text", value: e.id });
      idIn.addEventListener("change", function () { e.id = idIn.value.trim(); });
      box.appendChild(el("label", { "class": "cf-field" }, [el("span", { text: "Name" }), idIn]));
    }
    (e.fields || []).forEach(function (f) {
      var input, val = e.props[f.key];
      if (f.type === "select") {
        input = el("select", {});
        f.options.forEach(function (o) { input.appendChild(el("option", { value: String(o[0]), text: o[1] })); });
        input.value = String(val);
      } else if (f.type === "bool") {
        input = el("input", { type: "checkbox" }); input.checked = !!val;
      } else if (f.type === "text") {
        input = el("input", { type: "text", value: String(val) });
      } else if (f.slider) {
        input = el("input", { type: "range", min: String(f.min), max: String(f.max), step: String(f.step || 0.01), value: String(val) });
      } else {
        input = el("input", { type: "text", value: typeof val === "number" ? CF.formatValue(val, f.unit).replace(/\s+/g, " ") : String(val), spellcheck: "false" });
      }
      var commit = function (live) {
        var nv;
        if (f.type === "bool") nv = input.checked;
        else if (f.type === "select") nv = isNaN(Number(input.value)) || input.value === "" ? input.value : (typeof f.def === "number" ? Number(input.value) : input.value);
        else if (f.type === "text") nv = input.value;
        else if (f.slider) nv = Number(input.value);
        else {
          try { nv = CF.parseValue(input.value.replace(f.unit, "").trim()); }
          catch (err) { input.classList.add("bad"); return; }
          if (f.min !== undefined && nv < f.min) nv = f.min;
          if (f.max !== undefined && nv > f.max) nv = f.max;
          input.classList.remove("bad");
        }
        if (!live) self.pushUndo();
        e.props[f.key] = nv;
        if (f.key === "model" && e.applyModel) e.applyModel();
        e.setup();
        self.sim.invalidate();
        if (!live && f.type !== "text") self.renderInspector();
      };
      input.addEventListener("change", function () { commit(false); });
      if (f.slider) input.addEventListener("input", function () { commit(true); });
      var lab = el("label", { "class": "cf-field" + (f.type === "bool" ? " cf-check" : "") }, [el("span", { text: f.label + (f.unit && f.type !== "select" && f.type !== "bool" ? " (" + f.unit + ")" : "") }), input]);
      box.appendChild(lab);
    });
    var actions = el("div", { "class": "cf-actions" });
    var addScope = function (q, label) {
      var on = self.scope.has(e, q);
      var b = el("button", { "class": on ? "on" : "", text: (on ? "\u2713 " : "+ ") + label });
      b.addEventListener("click", function () { if (self.scope.has(e, q)) self.scope.remove(e, q); else self.scope.add(e, q); self.renderInspector(); });
      actions.appendChild(b);
    };
    if (e.postCount !== 0 && e.type !== "ground" && e.type !== "wire" && e.type !== "label") {
      addScope("v", "Scope V");
      if (e.getPosts().length === 2 || e.type === "npn" || e.type === "pnp" || /mos|jfet/.test(e.type)) addScope("i", "Scope I");
    }
    var rot = el("button", { text: "\u21bb Rotate" }); rot.addEventListener("click", function () { self.rotateSelection(); });
    var del = el("button", { "class": "danger", text: "Delete" }); del.addEventListener("click", function () { self.deleteSelection(); });
    actions.appendChild(rot); actions.appendChild(del);
    box.appendChild(actions);
    box.appendChild(el("div", { "class": "cf-readings", id: "cf-readings" }));
    this.updateReadings();
  };

  Studio.prototype.updateReadings = function () {
    var r = $("cf-readings");
    if (!r) return;
    var e = this.selection[0];
    if (!e) {
      r.textContent = this.sim.elements.length ? "Simulated time " + CF.formatValue(this.sim.t, "s") : "";
      return;
    }
    var info;
    try { info = e.getInfo().slice(1); } catch (err) { info = []; }
    r.innerHTML = "";
    info.forEach(function (l) { r.appendChild(el("div", { text: l })); });
  };

  // ------------------------------------------------------------------
  // SPICE export (shared with tests through CF.toSpice)
  // ------------------------------------------------------------------
  CF.toSpice = function (sim, title) {
    if (!sim.analyzed) sim.analyze();
    var names = { 0: "0" };
    sim.elements.forEach(function (e) {
      if (e.labelName && e.nodes && e.nodes.length) names[e.nodes[0]] = String(e.labelName()).replace(/[^A-Za-z0-9_]/g, "_");
    });
    var node = function (n) { return names[n] || ("N" + n); };
    var lines = ["* " + (title || "CircuitForge Studio circuit"), "* Exported by CircuitForge Studio"];
    var models = {}, skipped = [], counters = {};
    var nm = function (e, letter) {
      var id = (e.id || "").replace(/[^A-Za-z0-9_]/g, "");
      if (!id || id[0].toUpperCase() !== letter) { counters[letter] = (counters[letter] || 0) + 1; id = letter + "x" + counters[letter]; }
      return id;
    };
    var g = function (v) { return Number(Number(v).toPrecision(6)).toString(); };
    sim.elements.forEach(function (e) {
      var N = e.nodes || [], n = node, p = e.props;
      switch (e.type) {
        case "resistor": lines.push(nm(e, "R") + " " + n(N[0]) + " " + n(N[1]) + " " + g(e.num("resistance"))); break;
        case "potentiometer":
          lines.push(nm(e, "R") + "a " + n(N[0]) + " " + n(N[2]) + " " + g(e.parts()[0]));
          lines.push(nm(e, "R") + "b " + n(N[2]) + " " + n(N[1]) + " " + g(e.parts()[1])); break;
        case "lamp": lines.push(nm(e, "R") + " " + n(N[0]) + " " + n(N[1]) + " " + g(e.res())); break;
        case "capacitor": case "capacitor_polar":
          lines.push(nm(e, "C") + " " + n(N[0]) + " " + n(N[1]) + " " + g(e.num("capacitance")) + (e.num("ic") ? " IC=" + g(e.num("ic")) : "")); break;
        case "inductor": lines.push(nm(e, "L") + " " + n(N[0]) + " " + n(N[1]) + " " + g(e.num("inductance"))); break;
        case "dcvoltage": lines.push(nm(e, "V") + " " + n(N[1]) + " " + n(N[0]) + " DC " + g(e.num("voltage"))); break;
        case "rail": lines.push(nm(e, "V") + " " + n(N[0]) + " 0 DC " + g(e.num("voltage"))); break;
        case "acvoltage": {
          var P = e.params(), id = nm(e, "V");
          if (P.wave === "sine") lines.push(id + " " + n(N[1]) + " " + n(N[0]) + " SIN(" + g(P.offset) + " " + g(P.amp) + " " + g(P.freq) + " 0 0 " + g(P.phase) + ") AC " + g(P.amp));
          else if (P.wave === "square" || P.wave === "pulse") {
            var T = 1 / P.freq, lo = P.wave === "pulse" ? P.offset : P.offset - P.amp, hi = P.offset + P.amp;
            lines.push(id + " " + n(N[1]) + " " + n(N[0]) + " PULSE(" + g(lo) + " " + g(hi) + " 0 " + g(T / 1000) + " " + g(T / 1000) + " " + g(T * P.duty) + " " + g(T) + ")");
          } else lines.push(id + " " + n(N[1]) + " " + n(N[0]) + " DC " + g(P.offset + (P.wave === "dc" ? P.amp : 0)));
          break;
        }
        case "currentsource": lines.push(nm(e, "I") + " " + n(N[0]) + " " + n(N[1]) + " DC " + g(e.num("current"))); break;
        case "diode": case "zener": case "led": {
          var mname = "D_" + (e.type === "led" ? "LED_" + p.color : e.type === "zener" ? "Z" + g(e.num("bv")).replace(".", "V") : p.model || "D");
          mname = mname.replace(/[^A-Za-z0-9_]/g, "_");
          models[mname] = ".model " + mname + " D(IS=" + g(e.num("is")) + " N=" + g(e.num("n")) + (e.num("bv") ? " BV=" + g(e.num("bv")) : "") + ")";
          lines.push(nm(e, "D") + " " + n(N[0]) + " " + n(N[1]) + " " + mname); break;
        }
        case "npn": case "pnp": {
          var bm = (e.type === "npn" ? "QN" : "QP") + "_B" + g(e.num("beta"));
          bm = bm.replace(/[^A-Za-z0-9_]/g, "_");
          models[bm] = ".model " + bm + " " + e.type.toUpperCase() + "(IS=" + g(e.num("is")) + " BF=" + g(e.num("beta")) + " BR=" + g(e.num("betar")) + ")";
          lines.push(nm(e, "Q") + " " + n(N[1]) + " " + n(N[0]) + " " + n(N[2]) + " " + bm); break;
        }
        case "nmos": case "pmos": {
          var mm = (e.type === "nmos" ? "MN" : "MP") + "_VT" + g(Math.abs(e.num("vt")));
          mm = mm.replace(/[^A-Za-z0-9_]/g, "_");
          models[mm] = ".model " + mm + " " + e.type.toUpperCase() + "(LEVEL=1 VTO=" + g(e.type === "pmos" ? -e.num("vt") : e.num("vt")) + " KP=" + g(e.num("beta")) + " LAMBDA=" + g(e.num("lambda")) + ")";
          lines.push(nm(e, "M") + " " + n(N[1]) + " " + n(N[0]) + " " + n(N[2]) + " " + n(N[2]) + " " + mm + " W=1 L=1"); break;
        }
        case "opamp": {
          var on = nm(e, "E");
          lines.push(on + " " + n(N[2]) + " 0 " + n(N[1]) + " " + n(N[0]) + " " + g(e.num("gain")) + " ; ideal, no rail limits");
          break;
        }
        case "ammeter": lines.push(nm(e, "V") + " " + n(N[0]) + " " + n(N[1]) + " DC 0 ; ammeter"); break;
        case "wire": case "ground": case "label": case "text": case "probe": case "voltmeter": case "logicout": break;
        default: skipped.push(e.title + (e.id ? " " + e.id : ""));
      }
    });
    Object.keys(models).forEach(function (k) { lines.push(models[k]); });
    if (skipped.length) lines.push("* Not exported (no SPICE primitive): " + skipped.join(", "));
    var ts = sim.maxTimeStep || 5e-6;
    lines.push(".tran " + g(ts) + " " + g(Math.max(ts * 1000, 1e-3)));
    lines.push(".end");
    return lines.join("\n") + "\n";
  };

  CF.Studio = Studio;
  CF.THEMES = THEMES;
  if (doc && $("cf-canvas")) {
    var start = function () { root.studio = new Studio(); root.studio.init(); };
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start); else start();
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
