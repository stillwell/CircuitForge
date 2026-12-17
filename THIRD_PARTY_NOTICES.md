# Third-party notices

CircuitForge is licensed under the GNU General Public License, version 3 or
later (see `LICENSE`). This file records outside work that CircuitForge
draws on, what was taken, and under which license.

## CircuitJS1 (Falstad circuit simulator)

- Project: https://github.com/sharpie7/circuitjs1
- Copyright (C) Paul Falstad, Iain Sharp and contributors
- License: GNU General Public License, version 2 or later (GPL-2.0-or-later)

CircuitForge Studio (`circuitforge/web/static/studio/`) follows the design
of CircuitJS1: a modified-nodal-analysis matrix rebuilt each step, elements
that stamp themselves, Newton iteration for nonlinear parts, companion
models for capacitors and inductors, current dots along wires, and the
oscilloscope view. The JavaScript was written fresh for CircuitForge rather
than translated line by line, but where it adapts CircuitJS1's approach it is
offered under GPL-2.0-or-later's "or later" option as part of this
GPL-3.0-or-later program. No CircuitJS1 artwork, example files or text were
copied.

## SPICE3 convergence algorithms

- Origin: SPICE3, University of California, Berkeley (BSD-style license);
  described in L. W. Nagel, "SPICE2: A Computer Program to Simulate
  Semiconductor Circuits" (1975) and T. Quarles, "Analysis of Performance and
  Convergence Issues for Circuit Simulation" (1989).

The junction voltage limiter (`pnjlim`), FET gate and drain limiters
(`fetlim`, `limvds`), gmin stepping and source stepping in
`circuitforge/components/active.py`, `circuitforge/simulation/newton.py` and
`studio/js/engine.js` are reimplementations of these published algorithms.
Device equations (Shockley diode, Ebers-Moll/Gummel-Poon transport model,
Shichman-Hodges MOSFET and JFET) are standard textbook models.

## SimulIDE

- Project: https://simulide.org
- License: GNU Affero General Public License, version 3 (AGPL-3.0)

SimulIDE was studied for its feature set and user experience (part
catalogue, logic and microcontroller simulation ideas). Because its license
is AGPL-3.0, **no SimulIDE source code is included** in CircuitForge.

## iCircuit

iCircuit is proprietary software. It served only as a reference for which
features a full simulator should offer. No iCircuit code, names, artwork or
visual design are used.
