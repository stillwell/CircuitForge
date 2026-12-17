/*
 * CircuitForge Studio — example circuits.
 *
 * Copyright (C) 2026 Robert Andrew Stillwell / Enlightec Ltd.
 * GPL-3.0-or-later.  These circuits are original to CircuitForge.
 */
(function (root) {
  "use strict";
  var CF = root.CircuitForge = root.CircuitForge || {};

  // P: a part between two points.  S: a single-point part (ground, rail,
  // probe, label, logic input/output, chips, text).
  function P(type, x1, y1, x2, y2, p) { return { type: type, x1: x1, y1: y1, x2: x2, y2: y2, p: p || {} }; }
  function S(type, x, y, p) { return { type: type, x1: x, y1: y, x2: x + 64, y2: y, p: p || {} }; }
  function W(x1, y1, x2, y2) { return P("wire", x1, y1, x2, y2); }
  /** Wires along a path of points. */
  function path() {
    var out = [];
    for (var i = 2; i < arguments.length; i += 2) out.push(W(arguments[i - 2], arguments[i - 1], arguments[i], arguments[i + 1]));
    return out;
  }

  function build(parts) {
    var flat = [], counts = {};
    (function add(list) { list.forEach(function (x) { if (Array.isArray(x)) add(x); else flat.push(x); }); })(parts);
    flat.forEach(function (o) {
      var C = CF.elements && CF.elements[o.type];
      var pre = C ? C.prototype.prefix : "";
      if (pre && !o.id) { counts[pre] = (counts[pre] || 0) + 1; o.id = pre + counts[pre]; }
    });
    return flat;
  }

  function ex(id, group, name, description, settings, parts, extra) {
    var o = { id: id, group: group, name: name, description: description, testTime: (extra && extra.testTime) || 0.02 };
    o.circuit = { format: "circuitforge-studio", version: 1, name: name, settings: settings, elements: build(parts),
                  scopes: (extra && extra.scopes) || [] };
    if (extra && extra.check) o.check = extra.check;
    return o;
  }

  var list = [];

  list.push(ex("ohms-law", "Basics", "Voltage divider (Ohm's law)",
    "Two resistors split 10 V in the ratio of their values. Click a resistor and change its value to see the meters update.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [P("dcvoltage", 0, 128, 0, 0, { voltage: 10 }), P("ammeter", 0, 0, 64, 0), P("resistor", 64, 0, 192, 0, { resistance: 1000 }),
     P("resistor", 192, 0, 192, 128, { resistance: 3000 }), W(192, 128, 0, 128), S("ground", 0, 128),
     W(192, 0, 272, 0), P("voltmeter", 272, 0, 272, 128), W(272, 128, 192, 128),
     S("text", 0, -80, { text: "V = I \u00d7 R.  The 3 k\u03a9 resistor gets 3/4 of the 10 V.", size: 14 })],
    { check: function (els) { return Math.abs(els[3].voltDiff() - 7.5) < 0.01; } }));

  list.push(ex("kcl", "Basics", "Parallel resistors (Kirchhoff's current law)",
    "The current from the battery splits between three branches. The meters show that the branch currents add up to the total.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [P("dcvoltage", 0, 160, 0, 0, { voltage: 12 }), P("ammeter", 0, 0, 96, 0), path(96, 0, 160, 0, 256, 0, 352, 0),
     P("ammeter", 160, 0, 160, 64), P("resistor", 160, 64, 160, 160, { resistance: 100 }),
     P("ammeter", 256, 0, 256, 64), P("resistor", 256, 64, 256, 160, { resistance: 220 }),
     P("ammeter", 352, 0, 352, 64), P("resistor", 352, 64, 352, 160, { resistance: 470 }),
     path(352, 160, 256, 160, 160, 160, 0, 160), S("ground", 0, 160)]));

  list.push(ex("rc-charge", "Basics", "RC charging and discharging",
    "A square wave charges a capacitor through a resistor. The scope shows the curve with time constant RC = 10 ms.",
    { timeStep: 1e-5, speed: 0.05, timePerDiv: 10e-3 },
    [P("acvoltage", 0, 128, 0, 0, { wave: "square", amp: 2.5, offset: 2.5, freq: 20 }),
     P("resistor", 0, 0, 128, 0, { resistance: 1000 }), P("capacitor", 128, 0, 128, 128, { capacitance: 10e-6 }),
     W(128, 128, 0, 128), S("ground", 0, 128), S("probe", 0, 0, { name: "Vin" }), S("probe", 128, 0, { name: "Vc" })],
    { testTime: 0.1 }));

  list.push(ex("rl", "Basics", "RL circuit",
    "An inductor resists changes in current. The current through it rises and falls with time constant L/R = 10 ms.",
    { timeStep: 1e-5, speed: 0.05, timePerDiv: 10e-3 },
    [P("acvoltage", 0, 128, 0, 0, { wave: "square", amp: 0.5, offset: 0.5, freq: 20 }),
     P("resistor", 0, 0, 128, 0, { resistance: 10 }), P("inductor", 128, 0, 128, 128, { inductance: 0.1 }),
     W(128, 128, 0, 128), S("ground", 0, 128), S("probe", 0, 0, { name: "Vin" })],
    { testTime: 0.1, scopes: [{ element: 2, quantity: "i" }] }));

  list.push(ex("lc-tank", "Basics", "LC tank oscillator",
    "A charged capacitor swaps its energy back and forth with an inductor at f = 1/(2\u03c0\u221aLC), about 503 Hz.",
    { timeStep: 1e-6, speed: 2e-3, timePerDiv: 1e-3 },
    [P("capacitor", 0, 0, 0, 128, { capacitance: 10e-6, ic: 5 }), W(0, 0, 128, 0), P("inductor", 128, 0, 128, 128, { inductance: 10e-3 }),
     W(128, 128, 0, 128), S("ground", 0, 128), S("probe", 0, 0, { name: "Vc" })],
    { testTime: 0.01, scopes: [{ element: 2, quantity: "i" }] }));

  list.push(ex("half-wave", "Power", "Half-wave rectifier",
    "A diode passes only the positive half of the AC wave, and the capacitor smooths it into DC with a little ripple.",
    { timeStep: 2e-5, speed: 0.05, timePerDiv: 10e-3 },
    [P("acvoltage", 0, 128, 0, 0, { wave: "sine", amp: 12, freq: 60 }), P("diode", 0, 0, 128, 0, { model: "1N4007" }),
     P("capacitor_polar", 128, 0, 128, 128, { capacitance: 470e-6 }), W(128, 0, 224, 0), P("resistor", 224, 0, 224, 128, { resistance: 1000 }),
     W(224, 128, 128, 128), W(128, 128, 0, 128), S("ground", 0, 128), S("probe", 0, 0, { name: "Vin" }), S("probe", 224, 0, { name: "Vout" })],
    { testTime: 0.1 }));

  list.push(ex("power-supply", "Power", "Transformer and bridge rectifier",
    "A 10:1 transformer steps 120 V AC down, four diodes rectify both halves of the wave, and a capacitor smooths it.",
    { timeStep: 2e-5, speed: 0.05, timePerDiv: 10e-3 },
    [P("acvoltage", 0, 32, 0, 0, { wave: "sine", amp: 170, freq: 60 }), W(0, 0, 64, 0), W(0, 32, 64, 32), S("ground", 0, 32),
     P("transformer", 64, 0, 128, 0, { inductance: 4, ratio: 0.1, coupling: 0.999 }),
     W(128, 0, 192, 0), W(128, 32, 256, 32),
     P("diode", 192, 0, 192, -64, { model: "1N4007" }), P("diode", 192, 96, 192, 0, { model: "1N4007" }),
     P("diode", 256, 32, 256, -64, { model: "1N4007" }), P("diode", 256, 96, 256, 32, { model: "1N4007" }),
     path(192, -64, 256, -64, 320, -64, 384, -64), path(192, 96, 256, 96, 320, 96, 384, 96),
     P("capacitor_polar", 320, -64, 320, 96, { capacitance: 1000e-6 }), P("resistor", 384, -64, 384, 96, { resistance: 100 }),
     S("ground", 384, 96), S("probe", 384, -64, { name: "Vout" })],
    { testTime: 0.1 }));

  list.push(ex("zener", "Power", "Zener voltage regulator",
    "The zener diode holds the load near 5.6 V. Change the supply voltage or the load to see how well it regulates.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [P("dcvoltage", 0, 128, 0, 0, { voltage: 12 }), P("resistor", 0, 0, 128, 0, { resistance: 220 }), P("zener", 128, 128, 128, 0, { bv: 5.6 }),
     W(128, 0, 224, 0), P("resistor", 224, 0, 224, 128, { resistance: 1000 }), W(224, 128, 128, 128), W(128, 128, 0, 128), S("ground", 0, 128),
     W(224, 0, 304, 0), P("voltmeter", 304, 0, 304, 128), W(304, 128, 224, 128)],
    { check: function (els) { return Math.abs(-els[2].voltDiff() - 5.6) < 0.15; } }));

  list.push(ex("led", "Basics", "LED and switch",
    "Click the switch to turn the LED on and off. The resistor limits the current to about 15 mA.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [P("dcvoltage", 0, 128, 0, 0, { voltage: 9 }), P("switch", 0, 0, 96, 0, { closed: true }), P("resistor", 96, 0, 224, 0, { resistance: 470 }),
     P("led", 224, 0, 224, 128, { color: "red" }), W(224, 128, 0, 128), S("ground", 0, 128)],
    { check: function (els) { return els[3].current > 0.012; } }));

  list.push(ex("dimmer", "Basics", "Lamp dimmer (potentiometer)",
    "The potentiometer works as a variable resistor. Scroll the mouse wheel over it, or drag its slider, to dim the lamp.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [P("dcvoltage", 0, 128, 0, 0, { voltage: 12 }), P("potentiometer", 0, 0, 128, 0, { resistance: 50, position: 0.3 }),
     path(128, 0, 128, 32, 64, 32), P("lamp", 64, 32, 64, 128, { voltage: 12, power: 5 }), W(64, 128, 0, 128), S("ground", 0, 128)]));

  list.push(ex("transistor-switch", "Transistors", "Transistor switch",
    "A small base current switches a much larger collector current. Click the logic input to turn the LED on and off.",
    { timeStep: 1e-5, speed: 1e-3, timePerDiv: 1e-3 },
    [S("rail", 160, -128, { voltage: 9 }), P("led", 160, -128, 160, -48, { color: "green" }), P("resistor", 160, -48, 160, 16, { resistance: 330 }),
     P("npn", 128, 32, 160, 32, { beta: 100 }), S("ground", 160, 48), P("resistor", 32, 32, 128, 32, { resistance: 10000 }),
     S("logicin", 32, 32, { state: true })],
    { check: function (els) { return els[1].current > 0.015; } }));

  list.push(ex("ce-amp", "Transistors", "Common-emitter amplifier",
    "A 10 mV signal comes out about 150 times bigger and upside down. The divider and emitter resistor set a stable bias point.",
    { timeStep: 2e-6, speed: 2e-3, timePerDiv: 0.5e-3 },
    [S("rail", 128, -160, { voltage: 12 }), W(96, -160, 128, -160),
     P("resistor", 96, 0, 96, -160, { resistance: 47000 }), P("resistor", 96, 128, 96, 0, { resistance: 10000 }), S("ground", 96, 128),
     P("npn", 96, 0, 128, 0, { beta: 150 }),
     P("resistor", 128, -160, 128, -48, { resistance: 4700 }), W(128, -48, 128, -16),
     P("resistor", 128, 16, 128, 128, { resistance: 1000 }), S("ground", 128, 128),
     W(128, 16, 192, 16), P("capacitor_polar", 192, 16, 192, 128, { capacitance: 100e-6, ic: 1.4 }), S("ground", 192, 128),
     P("capacitor", 128, -48, 256, -48, { capacitance: 10e-6, ic: 5.4 }), P("resistor", 256, -48, 256, 128, { resistance: 10000 }), S("ground", 256, 128),
     P("acvoltage", -64, 128, -64, 0, { wave: "sine", amp: 0.01, freq: 1000 }), S("ground", -64, 128), W(-64, 0, 32, 0),
     P("capacitor", 32, 0, 96, 0, { capacitance: 10e-6, ic: -2.1 }),
     S("probe", -64, 0, { name: "Vin" }), S("probe", 256, -48, { name: "Vout" })],
    { testTime: 0.01 }));

  list.push(ex("inverting-amp", "Op-amps", "Inverting amplifier",
    "With 10 k\u03a9 in and 100 k\u03a9 of feedback the op-amp gives a gain of \u221210. Raise the input above 1.5 V to see it clip at the rails.",
    { timeStep: 2e-6, speed: 2e-3, timePerDiv: 0.5e-3 },
    [P("opamp", 96, 0, 160, 0, {}), P("acvoltage", 0, 112, 0, 32, { wave: "sine", amp: 0.5, freq: 1000 }), W(0, 32, 0, -16), S("ground", 0, 112),
     P("resistor", 0, -16, 96, -16, { resistance: 10000 }), W(96, -16, 96, -64), P("resistor", 96, -64, 160, -64, { resistance: 100000 }),
     W(160, -64, 160, 0), S("ground", 96, 16), W(160, 0, 224, 0), P("resistor", 224, 0, 224, 112, { resistance: 10000 }), S("ground", 224, 112),
     S("probe", 0, 32, { name: "Vin" }), S("probe", 224, 0, { name: "Vout" })],
    { testTime: 0.005 }));

  list.push(ex("integrator", "Op-amps", "Integrator (square to triangle)",
    "The capacitor in the feedback path integrates the square wave into a triangle wave. The 1 M\u03a9 resistor stops the output drifting.",
    { timeStep: 2e-6, speed: 2e-3, timePerDiv: 0.5e-3 },
    [P("opamp", 96, 0, 160, 0, {}), P("acvoltage", 0, 112, 0, 32, { wave: "square", amp: 1, freq: 1000 }), W(0, 32, 0, -16), S("ground", 0, 112),
     P("resistor", 0, -16, 96, -16, { resistance: 10000 }), W(96, -16, 96, -64), P("capacitor", 96, -64, 160, -64, { capacitance: 0.1e-6, ic: -0.25 }),
     W(96, -64, 96, -112), P("resistor", 96, -112, 160, -112, { resistance: 1e6 }), W(160, -112, 160, -64),
     W(160, -64, 160, 0), S("ground", 96, 16), S("probe", 0, 32, { name: "Vin" }), S("probe", 160, 0, { name: "Vout" })],
    { testTime: 0.005 }));

  list.push(ex("blinker-555", "Timers", "555 LED blinker",
    "A 555 timer in astable mode charges and discharges the capacitor between 1/3 and 2/3 of the supply, flashing the LED about once a second.",
    { timeStep: 2e-4, speed: 1, timePerDiv: 0.5 },
    [S("timer555", 0, 0), S("rail", -64, -64, { voltage: 9 }), W(-64, -64, 0, -64), W(0, -64, 0, 0), W(0, -64, 80, -64), W(80, -64, 80, 0),
     P("resistor", -64, -64, -64, 16, { resistance: 1000 }), W(-64, 16, 0, 16), P("resistor", -64, 16, -64, 96, { resistance: 68000 }),
     path(-64, 96, -16, 96, -16, 48, 0, 48), W(0, 32, 0, 48),
     P("capacitor", -64, 96, -64, 160, { capacitance: 10e-6 }), S("ground", -64, 160),
     W(80, 32, 112, 32), P("capacitor", 112, 32, 112, 96, { capacitance: 10e-9 }), S("ground", 112, 96), S("ground", 80, 48),
     W(80, 16, 160, 16), P("resistor", 160, 16, 256, 16, { resistance: 470 }), P("led", 256, 16, 256, 96, { color: "red" }), S("ground", 256, 96),
     S("probe", -64, 96, { name: "Vcap" }), S("probe", 80, 16, { name: "Out" })],
    { testTime: 2 }));

  list.push(ex("logic-gates", "Digital", "Logic gates",
    "Click the A and B inputs to try every combination and watch the AND, XOR and OR outputs.",
    { timeStep: 1e-4, speed: 0.1, timePerDiv: 0.01 },
    [S("logicin", 0, 0, { state: true }), S("logicin", 0, 224, { state: false }),
     path(0, 0, 48, 0, 96, 0), path(48, 0, 48, 80, 96, 80), path(48, 80, 48, 160, 96, 160),
     path(0, 224, 64, 224, 64, 192, 96, 192), path(64, 192, 64, 112, 96, 112), path(64, 112, 64, 32, 96, 32),
     P("and", 96, 16, 160, 16), P("xor", 96, 96, 160, 96), P("or", 96, 176, 160, 176),
     W(160, 16, 208, 16), W(160, 96, 208, 96), W(160, 176, 208, 176),
     S("logicout", 208, 16), S("logicout", 208, 96), S("logicout", 208, 176),
     S("text", 260, 10, { text: "A AND B" }), S("text", 260, 90, { text: "A XOR B" }), S("text", 260, 170, { text: "A OR B" }),
     S("text", -60, -40, { text: "A" }), S("text", -60, 184, { text: "B" })]));

  list.push(ex("counter-7seg", "Digital", "Counter and 7-segment display",
    "A clock drives a 4-bit counter. The decoder turns the count into segments on the display. Click Reset to start again from 0.",
    { timeStep: 1e-3, speed: 1, timePerDiv: 1 },
    [S("clock", 0, 0, { freq: 2 }), W(0, 0, 32, 0), S("counter", 32, 0, { modulus: "10" }), S("logicin", 0, 48, { state: false }), W(0, 48, 32, 48),
     W(128, 0, 160, 0), W(128, 16, 160, 16), W(128, 32, 160, 32), W(128, 48, 160, 48), S("decoder7", 160, 0),
     W(224, 0, 288, 0), W(224, 16, 288, 16), W(224, 32, 288, 32), W(224, 48, 288, 48), W(224, 64, 288, 64), W(224, 80, 288, 80), W(224, 96, 288, 96),
     S("seg7", 288, 0, { color: "red" }), S("text", -40, 70, { text: "Reset" })],
    { testTime: 3 }));

  list.push(ex("sr-latch", "Digital", "SR latch from NOR gates",
    "Two cross-coupled NOR gates remember one bit. R starts high, holding Q low. Turn R off, then click S on and off: Q stays set until you pulse R again.",
    { timeStep: 1e-4, speed: 0.1, timePerDiv: 0.01 },
    [S("logicin", 0, 0, { state: true }), S("logicin", 0, 144, { state: false }),
     P("nor", 96, 16, 160, 16), P("nor", 96, 128, 160, 128),
     W(0, 0, 96, 0), W(0, 144, 96, 144),
     path(160, 16, 192, 16), path(192, 16, 192, 64, 64, 64, 64, 112, 96, 112),
     path(160, 128, 208, 128), path(208, 128, 208, 80, 80, 80, 80, 32, 96, 32),
     W(192, 16, 256, 16), W(208, 128, 256, 128), S("logicout", 256, 16), S("logicout", 256, 128),
     S("text", -64, -36, { text: "R" }), S("text", -64, 108, { text: "S" }), S("text", 300, 6, { text: "Q" }), S("text", 300, 118, { text: "Q\u0305" })]));

  list.push(ex("motor", "Motors", "DC motor",
    "When the switch closes the motor draws a big starting current, then speeds up until its back-EMF nearly cancels the supply.",
    { timeStep: 1e-4, speed: 0.2, timePerDiv: 0.1 },
    [P("dcvoltage", 0, 128, 0, 0, { voltage: 12 }), P("switch", 0, 0, 96, 0, { closed: true }), P("ammeter", 96, 0, 192, 0),
     P("motor", 192, 0, 192, 128, { resistance: 2, kv: 0.02, inertia: 2e-5 }), W(192, 128, 0, 128), S("ground", 0, 128)],
    { testTime: 0.5, scopes: [{ element: 3, quantity: "i" }] }));

  CF.examples = list;
})(typeof globalThis !== "undefined" ? globalThis : this);
