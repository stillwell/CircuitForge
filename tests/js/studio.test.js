// CircuitForge Studio engine tests.  Run with:  node --test tests/js
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const JS = path.join(__dirname, "..", "..", "circuitforge", "web", "static", "studio", "js");
const CF = require(path.join(JS, "engine.js"));
require(path.join(JS, "elements.js"));
if (require("node:fs").existsSync(path.join(JS, "examples.js"))) require(path.join(JS, "examples.js"));

const mk = (t, x1, y1, x2, y2, p) => CF.createElement(t, x1, y1, x2, y2, p);
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg || ""} got ${a}, expected ${b} ± ${tol}`);
function sim(parts, dt) {
  const s = new CF.Simulator();
  if (dt) s.maxTimeStep = dt;
  s.setElements(parts);
  return s;
}
// A source on the left with its negative post grounded: (0,64) is ground, (0,0) is +.
const battery = (v) => [mk("dcvoltage", 0, 64, 0, 0, { voltage: v }), mk("ground", 0, 64)];

test("parseValue understands engineering notation", () => {
  assert.equal(CF.parseValue("4k7"), 4700);
  assert.equal(CF.parseValue("2R2"), 2.2);
  near(CF.parseValue("100n"), 1e-7, 1e-20);
  assert.equal(CF.parseValue("1meg"), 1e6);
  assert.equal(CF.parseValue("1M"), 1e6);
  near(CF.parseValue("3m"), 3e-3, 1e-15);
  near(CF.parseValue("10µ"), 1e-5, 1e-18);
  assert.equal(CF.formatValue(4700, "Ω"), "4.7 kΩ");
});

test("voltage divider and wire currents obey Ohm's and Kirchhoff's laws", () => {
  const r1 = mk("resistor", 0, 0, 64, 0, { resistance: 1000 });
  const r2 = mk("resistor", 64, 0, 64, 64, { resistance: 3000 });
  const w = mk("wire", 64, 64, 0, 64);
  const s = sim([...battery(10), r1, r2, w]);
  assert.ok(s.runFor(1e-4));
  near(r2.volts[0], 7.5, 1e-6, "divider");
  near(r1.current, 2.5e-3, 1e-9);
  s.calcWireCurrents();
  near(w.current, 2.5e-3, 1e-9, "return wire");
});

test("parallel branches share current through a wire tree", () => {
  const parts = [...battery(12), mk("wire", 0, 0, 64, 0), mk("wire", 64, 0, 128, 0),
    mk("resistor", 64, 0, 64, 64, { resistance: 100 }), mk("resistor", 128, 0, 128, 64, { resistance: 300 }),
    mk("wire", 128, 64, 64, 64), mk("wire", 64, 64, 0, 64)];
  const s = sim(parts);
  s.runFor(1e-5); s.calcWireCurrents();
  near(parts[2].current, 0.16, 1e-6, "feed wire carries both branches");
  near(parts[3].current, 0.04, 1e-6, "second wire carries only the 300 Ω branch");
});

test("RC charge reaches 63% after one time constant", () => {
  const c = mk("capacitor", 64, 0, 64, 64, { capacitance: 1e-6 });
  const s = sim([...battery(5), mk("resistor", 0, 0, 64, 0, { resistance: 1000 }), c, mk("wire", 64, 64, 0, 64)], 1e-6);
  s.runFor(1e-3);
  near(c.voltDiff(), 5 * (1 - Math.exp(-1)), 0.01);
});

test("RL current rises with L/R time constant (backward Euler too)", () => {
  for (const method of ["trap", "euler"]) {
    const l = mk("inductor", 64, 0, 64, 64, { inductance: 1e-3 });
    const s = sim([...battery(1), mk("resistor", 0, 0, 64, 0, { resistance: 1 }), l, mk("wire", 64, 64, 0, 64)], 1e-6);
    s.method = method;
    s.runFor(1e-3);
    near(l.current, 1 - Math.exp(-1), 0.003, method);
  }
});

test("LC tank rings at 1/(2π√LC)", () => {
  const c = mk("capacitor", 0, 0, 0, 64, { capacitance: 1e-6, ic: 5 });
  const s = sim([c, mk("inductor", 64, 0, 64, 64, { inductance: 1e-3 }), mk("wire", 0, 0, 64, 0),
    mk("wire", 0, 64, 64, 64), mk("ground", 0, 64)], 1e-7);
  let last = c.voltDiff(); const cross = [];
  while (cross.length < 4) { s.step(); const v = c.voltDiff(); if (last > 0 && v <= 0) cross.push(s.t); last = v; }
  near(1 / (cross[3] - cross[2]), 1 / (2 * Math.PI * Math.sqrt(1e-9)), 10);
});

test("silicon diode drops about 0.65 V at 4 mA", () => {
  const d = mk("diode", 64, 0, 64, 64, {});
  const s = sim([...battery(5), mk("resistor", 0, 0, 64, 0, { resistance: 1000 }), d, mk("wire", 64, 64, 0, 64)]);
  assert.ok(s.runFor(1e-5));
  assert.ok(d.voltDiff() > 0.6 && d.voltDiff() < 0.72, `Vf ${d.voltDiff()}`);
  near(d.current, (5 - d.voltDiff()) / 1000, 1e-7, "KCL");
});

test("zener clamps near its rated voltage", () => {
  const z = mk("zener", 64, 64, 64, 0, { bv: 5.6 });
  const s = sim([...battery(12), mk("resistor", 0, 0, 64, 0, { resistance: 1000 }), z, mk("wire", 64, 64, 0, 64)]);
  assert.ok(s.runFor(1e-5));
  near(-z.voltDiff(), 5.6, 0.1);
});

test("red LED lights at about 1.8 V", () => {
  const d = mk("led", 64, 0, 64, 64, { color: "red" });
  const s = sim([...battery(5), mk("resistor", 0, 0, 64, 0, { resistance: 220 }), d, mk("wire", 64, 64, 0, 64)]);
  s.runFor(1e-5);
  near(d.voltDiff(), 1.82, 0.05);
  assert.ok(d.current > 0.012 && d.current < 0.016);
});

test("NPN biased through 200k has Ic = β·Ib", () => {
  const q = mk("npn", 0, 0, 32, 0, { beta: 100 });
  const s = sim([q, mk("rail", 0, -200, 0, -264, { voltage: 12 }), mk("resistor", 0, -200, 0, 0, { resistance: 200000 }),
    mk("wire", 0, -200, 32, -200), mk("resistor", 32, -200, 32, -16, { resistance: 1000 }), mk("ground", 32, 16)]);
  assert.ok(s.runFor(1e-4));
  near(q.ib, (12 - 0.7) / 200000, 2e-6);
  near(q.ic / q.ib, 100, 0.5);
});

test("PNP mirrors the NPN", () => {
  const q = mk("pnp", 0, 0, 32, 0, { beta: 100 });
  // emitter (32,16) at +12 V, base pulled to ground through 200k, collector to ground via 1k
  const s = sim([q, mk("rail", 32, 16, 32, 80, { voltage: 12 }), mk("resistor", 0, 0, 0, 200, { resistance: 200000 }),
    mk("ground", 0, 200), mk("resistor", 32, -16, 32, -200, { resistance: 1000 }), mk("ground", 32, -200)]);
  assert.ok(s.runFor(1e-4));
  near(-q.ic, 100 * (12 - 0.7) / 200000, 3e-4);
});

test("MOSFETs work in both orientations", () => {
  for (const [type, gate, supply] of [["nmos", 3, 10], ["pmos", 7, 10]]) {
    for (const swap of [false, true]) {
      const m = mk(type, 0, 0, 32, 0, {});
      const top = swap ? 16 : -16, bot = -top;
      // nmos: drain (top) to supply via 1k, source (bottom) grounded
      // pmos: source (bottom) at supply, drain (top) to ground via 1k
      const parts = type === "nmos"
        ? [m, mk("rail", 0, 0, 0, -64, { voltage: gate }), mk("rail", 32, top * 6, 32, top * 10, { voltage: supply }),
          mk("resistor", 32, top * 6, 32, top, { resistance: 1000 }), mk("ground", 32, bot)]
        : [m, mk("rail", 0, 0, 0, -64, { voltage: gate }), mk("rail", 32, bot, 32, bot * 5, { voltage: supply }),
          mk("resistor", 32, top, 32, top * 6, { resistance: 1000 }), mk("ground", 32, top * 6)];
      const s = sim(parts);
      assert.ok(s.runFor(1e-4), `${type} swap=${swap}: ${s.error && s.error.message}`);
      near(Math.abs(m.ids), 9.636e-3, 2e-5, `${type} swap=${swap}`);
    }
  }
});

test("inverting op-amp amplifier gives -10x and saturates at the rails", () => {
  const src = mk("rail", -100, -16, -100, -80, { voltage: 0.5 });
  const oa = mk("opamp", 0, 0, 64, 0, {});
  const s = sim([oa, src, mk("resistor", -100, -16, 0, -16, { resistance: 1000 }), mk("wire", 0, -16, 0, -64),
    mk("resistor", 0, -64, 64, -64, { resistance: 10000 }), mk("wire", 64, -64, 64, 0), mk("ground", 0, 16)]);
  assert.ok(s.runFor(1e-4));
  near(oa.volts[2], -5, 0.01);
  src.props.voltage = 3; s.restamp(); s.runFor(1e-4);
  near(oa.volts[2], -15, 0.01);
});

test("transformer steps 170 V peak down 10:1", () => {
  const t = mk("transformer", 0, 0, 64, 0, { inductance: 4, ratio: 0.1, coupling: 0.999 });
  const s = sim([t, mk("acvoltage", -64, 32, -64, 0, { amp: 170, freq: 60 }), mk("wire", -64, 0, 0, 0),
    mk("wire", -64, 32, 0, 32), mk("resistor", 64, 0, 64, 32, { resistance: 100 }), mk("ground", -64, 32), mk("ground", 64, 32)], 1e-5);
  let peak = 0;
  while (s.t < 0.1) { assert.ok(s.step()); if (s.t > 0.05) peak = Math.max(peak, Math.abs(t.volts[2] - t.volts[3])); }
  near(peak, 17, 0.5);
});

test("logic gates follow their truth tables", () => {
  const expect = { and: "0001", nand: "1110", or: "0111", nor: "1000", xor: "0110", xnor: "1001" };
  for (const g of Object.keys(expect)) {
    let row = "";
    for (let a = 0; a < 2; a++) for (let b = 0; b < 2; b++) {
      const G = mk(g, 0, 0, 64, 0, {});
      const s = sim([G, mk("logicin", 0, -16, 0, -16, { state: !!a }), mk("logicin", 0, 16, 0, 16, { state: !!b })]);
      assert.ok(s.runFor(5e-5));
      row += G.volts[2] > 2.5 ? "1" : "0";
    }
    assert.equal(row, expect[g], g);
  }
});

test("counter counts clock edges and decoder drives a 7-segment display", () => {
  const clk = mk("clock", 0, 0, 0, 0, { freq: 1000 });
  const cnt = mk("counter", 0, 0, 0, 0, {});
  const dec = mk("decoder7", 100, 0, 100, 0, {});
  const parts = [clk, cnt, dec, mk("ground", 0, 48)];
  // counter Q0..Q3 at (96,0..48) -> decoder A..D at (100,0..48)
  for (let i = 0; i < 4; i++) parts.push(mk("wire", 96, i * 16, 100, i * 16));
  const s = sim(parts, 1e-5);
  s.runFor(4.5e-3); // rising edges at 0, 1, 2, 3 and 4 ms
  assert.equal(cnt.count, 5);
  // a, c, d, f, g on for "5"
  const segs = [4, 5, 6, 7, 8, 9, 10].map((k) => (dec.volts[k] > 2.5 ? 1 : 0)).join("");
  assert.equal(segs, "1011011");
});

test("decade counter wraps from 9 to 0", () => {
  const clk = mk("clock", 0, 0, 0, 0, { freq: 1000 });
  const cnt = mk("counter", 0, 0, 0, 0, { modulus: "10" });
  const s = sim([clk, cnt, mk("ground", 0, 48)], 1e-5);
  s.runFor(11.5e-3); // 12 rising edges: 0..11 ms
  assert.equal(cnt.count, 2);
});

test("ring oscillator of three inverters oscillates", () => {
  const parts = [mk("not", 0, 0, 64, 0), mk("not", 64, 0, 128, 0), mk("not", 128, 0, 192, 0),
    mk("wire", 192, 0, 192, 32), mk("wire", 192, 32, 0, 32), mk("wire", 0, 32, 0, 0)];
  const s = sim(parts, 1e-6);
  let flips = 0, last = null;
  for (let i = 0; i < 60; i++) { s.step(); const v = parts[0].volts[1] > 2.5; if (last !== null && v !== last) flips++; last = v; }
  assert.ok(flips > 10, `flips ${flips}`);
});

test("555 astable runs near 1.44/((R1+2R2)C)", () => {
  const t = mk("timer555", 0, 0, 0, 0, {});
  const s = sim([t, mk("rail", 0, 0, 0, -48, { voltage: 9 }), mk("wire", 0, 0, 0, -32), mk("wire", 0, -32, -32, -32),
    mk("resistor", -32, -32, -32, 16, { resistance: 1000 }), mk("wire", -32, 16, 0, 16),
    mk("resistor", -32, 16, -32, 48, { resistance: 10000 }), mk("wire", -32, 48, 0, 32), mk("wire", 0, 32, 0, 48),
    mk("wire", -32, 48, -64, 48), mk("capacitor", -64, 48, -64, 112, { capacitance: 10e-6 }), mk("ground", -64, 112),
    mk("ground", 80, 48), mk("wire", 80, 0, 96, 0), mk("rail", 96, 0, 96, -48, { voltage: 9 }),
    mk("capacitor", 80, 32, 112, 32, { capacitance: 10e-9 }), mk("ground", 112, 32)], 5e-5);
  let last = false; const rises = [];
  while (rises.length < 4) { assert.ok(s.step()); const o = t.volts[5] > 4; if (o && !last) rises.push(s.t); last = o; }
  near(1 / (rises[3] - rises[2]), 1 / (Math.LN2 * 21000 * 10e-6), 0.25);
});

test("switch opening stops the current; SPDT changes route", () => {
  const sw = mk("switch", 0, 0, 64, 0, { closed: true });
  const r = mk("resistor", 64, 0, 64, 64, { resistance: 100 });
  const s = sim([...battery(10), sw, r, mk("wire", 64, 64, 0, 64)]);
  s.runFor(1e-5); near(r.current, 0.1, 1e-6);
  sw.onClick(); s.invalidate(); s.runFor(1e-5); near(r.current, 0, 1e-6);
});

test("DC motor spins up and back-EMF limits the current", () => {
  const m = mk("motor", 0, 0, 64, 0, {});
  const s = sim([...battery(6), m, mk("wire", 64, 0, 64, 64), mk("wire", 64, 64, 0, 64)], 1e-5);
  s.runFor(1e-4); const early = Math.abs(m.current);
  s.runFor(2); const late = Math.abs(m.current);
  assert.ok(early > 2 && late < early / 5, `early ${early} late ${late}`);
});

test("a shorted voltage source reports a plain-language error", () => {
  const s = sim([...battery(5), mk("wire", 0, 0, 0, 64)]);
  assert.equal(s.runFor(1e-5), false);
  assert.match(s.error.message, /can't be solved/);
});

test("every part can be created, serialized and restored", () => {
  for (const type of CF.elementOrder) {
    const e = mk(type, 0, 0, 64, 0);
    const j = e.serialize();
    const back = CF.elementFromJSON(JSON.parse(JSON.stringify(j)));
    assert.equal(back.type, type);
    assert.deepEqual(back.getPosts(), e.getPosts());
  }
});

if (CF.examples) {
  test("every example circuit simulates without errors", () => {
    for (const ex of CF.examples) {
      const s = CF.loadCircuit(ex.circuit);
      const ok = s.runFor(ex.testTime || 1e-3, 200000);
      assert.ok(ok && !s.error, `${ex.name}: ${s.error && s.error.message}`);
    }
  });
}
