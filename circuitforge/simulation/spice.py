"""SPICE netlist parser and writer.

We accept a useful subset of SPICE2/3 (ngspice-flavoured) syntax:

    * comment line                    ; inline comment    $ inline comment
    Rxxx n1 n2 value
    Cxxx n1 n2 value [IC=v]
    Lxxx n1 n2 value [IC=i]
    Kxxx Lyyy Lzzz k                  (mutual inductance)
    Vxxx n+ n- [[DC] value] [AC mag [phase]] [SIN(...)|PULSE(...)|PWL(...)|EXP(...)]
    Ixxx n+ n- (same forms; time functions are not supported on I sources)
    Dxxx n+ n- model [area]
    Qxxx nc nb ne [ns] model [area]
    Mxxx nd ng ns nb model [L=...] [W=...]
    Jxxx nd ng ns model [area]
    Exxx nout+ nout- nc+ nc- gain    (VCVS)
    Gxxx nout+ nout- nc+ nc- gm      (VCCS)
    Hxxx nout+ nout- vsense gain     (CCVS) — vsense is a V source ref
    Fxxx nout+ nout- vsense gain     (CCCS)
    Xxxx n1 n2 ... subname [params: k=v ...]   (subcircuit instance)
    .model name TYPE(params)
    .subckt name n1 n2 ... [params: k=v ...]
    .ends
    .param name=value ...
    .global n1 n2 ...
    .include "file.lib"   (also .inc, and .lib with a single argument)
    .tran / .dc / .ac / .op / .options / ...   (kept in ``directives``)
    .end

Keywords and scale letters are case-insensitive. ``{expr}`` is evaluated
with a small safe arithmetic evaluator against ``.param`` / subcircuit
parameters.

Subcircuits are flattened: every element and internal net of instance
``X1`` is prefixed with ``X1.`` (``X1.R1``, ``X1.n1``); nested instances
give ``X1.X2.n1``. Ground (``0``/``gnd``) and ``.global`` nets are not
prefixed.

``parse_spice`` returns ``(Netlist, directives)``. Anything it did not
handle (unsupported element letters, ``POLY`` sources, unknown model
parameters, refused ``.include`` files, ...) is listed in
``netlist.warnings`` so callers can show it instead of silently simulating
part of the circuit. Unparsed element lines are also appended to the
directives as ``# unparsed: <line>``.
"""

import ast
import math
import os
import re

from circuitforge.core.netlist import Netlist, GROUND_ALIASES
from circuitforge.core.units import parse_value


MAX_INCLUDE_DEPTH = 16
MAX_INCLUDE_BYTES = 16 * 1024 * 1024
MAX_SUBCKT_DEPTH = 32
MAX_ELEMENTS = 100_000
MAX_EXPR_LEN = 2000

# Directives the rest of CircuitForge knows how to use or can safely ignore.
_KNOWN_DIRECTIVES = {
    ".tran", ".ac", ".dc", ".op", ".options", ".option", ".opt",
    ".print", ".plot", ".probe", ".save", ".title", ".temp", ".ic",
    ".nodeset", ".width",
}

_FUNC_RE = re.compile(r"\b(SIN|PULSE|PWL|EXP|SFFM|AM)\s*\(([^)]*)\)", re.IGNORECASE)
_BRACE_RE = re.compile(r"\{([^{}]*)\}")

# .model parameter name -> device attribute name, per device letter.
_MODEL_PARAM_MAP = {
    "D": {"IS": "Is", "N": "n", "RS": "Rs", "BV": "BV", "IBV": "IBV", "CJO": "Cj0", "CJ0": "Cj0"},
    "Q": {"IS": "Is", "BF": "Bf", "BR": "Br", "VAF": "Va", "VA": "Va"},
    "M": {"KP": "Kp", "VTO": "Vth", "VT0": "Vth", "LAMBDA": "lambda_",
          "W": "W", "L": "L"},
    "J": {"BETA": "Beta", "VTO": "Vto", "VT0": "Vto", "LAMBDA": "lambda_"},
}
_MODEL_TYPES = {
    "D": {"D"},
    "Q": {"NPN", "PNP"},
    "M": {"NMOS", "PMOS"},
    "J": {"NJF", "PJF"},
}
# Model parameters that carry no information for our models; not warned about.
_SILENT_MODEL_PARAMS = {"LEVEL", "MFG", "TYPE", "ICRATING", "VCEO", "IAVE",
                        "VPK", "VERSION"}

_UNSUPPORTED_ELEMENTS = {
    "B": "behavioural source", "S": "voltage-controlled switch",
    "W": "current-controlled switch", "T": "transmission line",
    "O": "lossy transmission line", "U": "uniform RC line / digital model",
    "Y": "transmission line", "A": "XSPICE code model", "P": "coupled line",
    "Z": "MESFET", "N": "OSDI device",
}


class SpiceParseError(ValueError):
    """Raised for decks that cannot be parsed at all (e.g. too large)."""


def _split_tokens(line):
    return [t for t in re.split(r"\s+", line.strip()) if t]


def parse_spice(text, base_dir=None):
    """Parse a SPICE deck. Returns (Netlist, directives_list).

    ``netlist.warnings`` lists everything that was not handled.
    ``base_dir`` is the directory ``.include`` files are resolved in; files
    outside it are refused. Without ``base_dir`` includes are ignored
    (with a warning).
    """
    return _Parser(base_dir).parse(text)


# ---------------------------------------------------------------------------
# safe expression evaluation for {expr} and .param

_NUM_LIT_RE = re.compile(
    r"(?<![A-Za-z_0-9.])((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(meg|mil|[tgkmunpfµμ])?([a-zA-Z]*)", re.IGNORECASE)

_ALLOWED_FUNCS = {
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "ln": math.log,
    "log10": math.log10, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "atan": math.atan, "abs": abs, "min": min, "max": max, "pow": pow,
    "floor": math.floor, "ceil": math.ceil,
}


def _eval_expr(expr, scope):
    """Evaluate an arithmetic expression with SPICE number literals."""
    if len(expr) > MAX_EXPR_LEN:
        raise ValueError("expression too long")

    def lit(m):
        num, scale, unit = m.group(1), m.group(2) or "", m.group(3) or ""
        try:
            return repr(parse_value(num + scale + unit))
        except ValueError:
            return m.group(0)

    src = _NUM_LIT_RE.sub(lit, expr.strip()).replace("^", "**")
    tree = ast.parse(src, mode="eval")
    lowered = {str(k).lower(): v for k, v in scope.items()}

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
                and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name):
            key = node.id.lower()
            if key == "pi":
                return math.pi
            if key in lowered:
                return float(lowered[key])
            raise ValueError(f"unknown parameter {node.id!r}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp):
            a, b = ev(node.left), ev(node.right)
            op = node.op
            if isinstance(op, ast.Add):
                return a + b
            if isinstance(op, ast.Sub):
                return a - b
            if isinstance(op, ast.Mult):
                return a * b
            if isinstance(op, ast.Div):
                return a / b
            if isinstance(op, ast.Mod):
                return a % b
            if isinstance(op, ast.Pow):
                return math.pow(a, b)
            raise ValueError("operator not allowed")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id.lower() in _ALLOWED_FUNCS and not node.keywords:
            return float(_ALLOWED_FUNCS[node.func.id.lower()](*[ev(a) for a in node.args]))
        raise ValueError("expression not allowed")

    return ev(tree)


def _norm_assign(s):
    """'W = 10u' -> 'W=10u'."""
    return re.sub(r"\s*=\s*", "=", s)


def _parse_assignments(tokens):
    out = []
    for t in tokens:
        if "=" in t:
            k, v = t.split("=", 1)
            out.append((k.strip(), v.strip()))
    return out


# ---------------------------------------------------------------------------

class _Subckt:
    def __init__(self, name, ports, defaults, origin):
        self.name = name
        self.ports = ports
        self.defaults = defaults        # list of (key, raw value)
        self.body = []                  # list of (line, origin)
        self.local_params = []          # .param lines inside the body
        self.origin = origin


class _Parser:
    def __init__(self, base_dir):
        self.base_dir = os.path.realpath(base_dir) if base_dir else None
        self.warnings = []
        self.models = {}                # lower name -> (TYPE, {PARAM: value})
        self.subckts = {}               # lower name -> _Subckt
        self.params = {}                # global .param values
        self.globals = set()
        self.nl = None
        self._element_count = 0
        self._model_warned = set()

    # ---- helpers ----
    def warn(self, origin, msg, line=None):
        text = f"{origin}: {msg}" if origin else msg
        if line is not None:
            text += f": {line}"
        self.warnings.append(text)

    def unparsed(self, origin, line, reason):
        self.nl.directives.append(f"# unparsed: {line}")
        self.warn(origin, reason, line)

    # ---- phase 1: physical -> logical lines, includes expanded ----
    @staticmethod
    def _strip_comment(raw):
        s = raw.rstrip("\r\n")
        if s.lstrip().startswith("*"):
            return ""
        if ";" in s:
            s = s.split(";", 1)[0]
        m = re.search(r"\s\$", s)
        if m:
            s = s[:m.start()]
        return s.rstrip()

    def _logical_lines(self, text, label, cur_dir, stack):
        """Yield (line, origin) after comment stripping, '+' continuation
        joining and .include expansion."""
        out = []
        for i, raw in enumerate(text.splitlines(), start=1):
            s = self._strip_comment(raw)
            if not s.strip():
                continue
            st = s.strip()
            if st.startswith("+"):
                if out:
                    prev, origin = out[-1]
                    out[-1] = (prev + " " + st[1:].strip(), origin)
                else:
                    self.warn(f"{label}:{i}", "continuation line with nothing to continue", st)
                continue
            out.append((st, f"{label}:{i}"))

        result = []
        for line, origin in out:
            low = line.lower()
            head = low.split(None, 1)[0]
            if head in (".include", ".inc", ".lib"):
                args = _split_tokens(line)[1:]
                if head == ".lib" and len(args) != 1:
                    self.warn(origin, ".lib with a section name is not supported", line)
                    continue
                if not args:
                    self.warn(origin, "empty .include", line)
                    continue
                inc_text, inc_dir, inc_path = self._read_include(args[0], cur_dir, stack, origin, line)
                if inc_text is None:
                    continue
                sub = self._logical_lines(inc_text, os.path.basename(inc_path), inc_dir,
                                          stack + [inc_path])
                for sl, so in sub:
                    if sl.lower().split(None, 1)[0] == ".end":
                        break
                    result.append((sl, so))
                continue
            result.append((line, origin))
        return result

    def _read_include(self, name, cur_dir, stack, origin, line):
        name = name.strip().strip('"').strip("'")
        if self.base_dir is None:
            self.warn(origin, "ignored .include (no base directory for this deck)", line)
            return None, None, None
        if len(stack) >= MAX_INCLUDE_DEPTH:
            self.warn(origin, "ignored .include (nesting too deep)", line)
            return None, None, None
        if not name or os.path.isabs(name) or name.startswith("~") or "\x00" in name:
            self.warn(origin, "refused .include (only paths relative to the deck's "
                              "folder are allowed)", line)
            return None, None, None
        cand = os.path.realpath(os.path.join(cur_dir or self.base_dir, name))
        try:
            inside = os.path.commonpath([cand, self.base_dir]) == self.base_dir
        except ValueError:
            inside = False
        if not inside:
            self.warn(origin, "refused .include (path leaves the deck's folder)", line)
            return None, None, None
        if cand in stack:
            self.warn(origin, "ignored .include (include cycle)", line)
            return None, None, None
        if not os.path.isfile(cand):
            self.warn(origin, ".include file not found", line)
            return None, None, None
        if os.path.getsize(cand) > MAX_INCLUDE_BYTES:
            self.warn(origin, ".include file too large", line)
            return None, None, None
        with open(cand, encoding="utf-8", errors="replace") as f:
            return f.read(), os.path.dirname(cand), cand

    # ---- main ----
    def parse(self, text):
        self.nl = nl = Netlist(name="spice-import")
        nl.warnings = self.warnings
        lines = text.splitlines()
        # first non-blank line is the title
        title_idx = None
        for i, ln in enumerate(lines):
            if ln.strip():
                nl.name = ln.strip()
                title_idx = i
                break
        if title_idx is None:
            return nl, nl.directives
        body_text = "\n".join([""] * (title_idx + 1) + lines[title_idx + 1:])
        root = self.base_dir
        logical = self._logical_lines(body_text, "line", root,
                                      [] if root is None else [])

        top_elements = []
        sub_stack = []
        in_control = False
        for line, origin in logical:
            toks = _split_tokens(line)
            head = toks[0].lower()
            if in_control:
                if head == ".endc":
                    in_control = False
                continue
            if head == ".control":
                in_control = True
                self.warn(origin, "ignored .control ... .endc block (ngspice scripting)")
                continue
            if head == ".subckt":
                if len(toks) < 2:
                    self.warn(origin, ".subckt without a name", line)
                    sub_stack.append(_Subckt("?", [], [], origin))
                    continue
                ports, defaults = [], []
                rest = _split_tokens(_norm_assign(" ".join(toks[2:])))
                for t in rest:
                    if t.lower() == "params:":
                        continue
                    if "=" in t:
                        k, v = t.split("=", 1)
                        defaults.append((k, v))
                    else:
                        ports.append(t)
                sub_stack.append(_Subckt(toks[1], ports, defaults, origin))
                continue
            if head == ".ends":
                if not sub_stack:
                    self.warn(origin, ".ends without .subckt", line)
                    continue
                sc = sub_stack.pop()
                if sc.name != "?":
                    if sc.name.lower() in self.subckts:
                        self.warn(origin, f"subcircuit {sc.name} redefined")
                    self.subckts[sc.name.lower()] = sc
                continue
            if head == ".model":
                self._parse_model(line, origin)
                if not sub_stack:
                    nl.directives.append(line)
                continue
            if head == ".param":
                assigns = _parse_assignments(_split_tokens(_norm_assign(" ".join(toks[1:]))))
                if sub_stack:
                    sub_stack[-1].local_params.extend(assigns)
                else:
                    for k, v in assigns:
                        try:
                            self.params[k.lower()] = self._value(v, self.params)
                        except (ValueError, ArithmeticError, SyntaxError) as e:
                            self.warn(origin, f"cannot evaluate .param {k}: {e}", line)
                    nl.directives.append(line)
                continue
            if head == ".global":
                self.globals.update(toks[1:])
                continue
            if sub_stack:
                if head == ".end":
                    self.warn(origin, ".end inside .subckt " + sub_stack[-1].name)
                    break
                sub_stack[-1].body.append((line, origin))
                continue
            if head == ".end":
                break
            if head.startswith("."):
                nl.directives.append(line)
                if head not in _KNOWN_DIRECTIVES:
                    self.warn(origin, f"directive {toks[0]} is not supported and was ignored",
                              line)
                continue
            top_elements.append((line, origin))

        for sc in sub_stack:
            self.warn(sc.origin, f".subckt {sc.name} has no matching .ends")

        self._instantiate(top_elements, prefix="", portmap={}, scope=dict(self.params),
                          path=())
        nl.models = {k: v for k, v in self.models.items()}
        nl.subckts = sorted(sc.name for sc in self.subckts.values())
        return nl, nl.directives

    # ---- values ----
    def _value(self, tok, scope):
        tok = tok.strip()
        if tok.startswith("{") and tok.endswith("}"):
            return _eval_expr(tok[1:-1], scope)
        if tok.startswith("'") and tok.endswith("'") and len(tok) > 1:
            return _eval_expr(tok[1:-1], scope)
        try:
            return parse_value(tok)
        except ValueError:
            if tok.lower() in {k.lower() for k in scope}:
                return _eval_expr(tok, scope)
            raise

    def _subst_braces(self, line, scope):
        def rep(m):
            return repr(_eval_expr(m.group(1), scope))
        return _BRACE_RE.sub(rep, line)

    # ---- .model ----
    def _parse_model(self, line, origin):
        m = re.match(r"\.model\s+(\S+)\s+([A-Za-z0-9_]+)\s*(.*)$", line, re.IGNORECASE)
        if not m:
            self.warn(origin, "malformed .model", line)
            return
        name, mtype, rest = m.group(1), m.group(2).upper(), m.group(3)
        rest = _norm_assign(rest.replace("(", " ").replace(")", " ").replace(",", " "))
        params = {}
        for t in _split_tokens(rest):
            if "=" not in t:
                if t.upper() not in ("AKO",):
                    self.warn(origin, f"model {name}: ignored token {t!r}")
                continue
            k, v = t.split("=", 1)
            try:
                params[k.upper()] = self._value(v, self.params)
            except (ValueError, ArithmeticError, SyntaxError):
                params[k.upper()] = v
        self.models[name.lower()] = (mtype, params)

    def _apply_model(self, dev, tag, model_name, origin):
        key = model_name.lower()
        if key not in self.models:
            self.warn(origin, f"{dev.ref}: model {model_name!r} not found; using defaults")
            return
        mtype, params = self.models[key]
        if mtype not in _MODEL_TYPES[tag]:
            self.warn(origin, f"{dev.ref}: model {model_name!r} has type {mtype}, "
                              f"expected one of {sorted(_MODEL_TYPES[tag])}")
            return
        if tag in ("Q", "M", "J") and hasattr(dev, "type_"):
            dev.type_ = mtype
        mapping = _MODEL_PARAM_MAP[tag]
        ignored = []
        for pname, pval in params.items():
            attr = mapping.get(pname)
            if attr and hasattr(dev, attr) and isinstance(pval, (int, float)):
                setattr(dev, attr, float(pval))
            elif pname not in _SILENT_MODEL_PARAMS:
                ignored.append(pname)
            try:
                dev.params[pname] = pval
            except (AttributeError, TypeError):
                pass
        if ignored and key not in self._model_warned:
            self._model_warned.add(key)
            self.warn(origin, f"model {model_name}: parameters not used by the "
                              f"simulator: {', '.join(sorted(ignored))}")

    # ---- elements ----
    def _add(self, comp):
        self._element_count += 1
        if self._element_count > MAX_ELEMENTS:
            raise SpiceParseError(f"deck expands to more than {MAX_ELEMENTS} elements")
        self.nl.add(comp)
        return comp

    def _instantiate(self, lines, prefix, portmap, scope, path):
        for line, origin in lines:
            try:
                self._element(line, origin, prefix, portmap, scope, path)
            except SpiceParseError:
                raise
            except RecursionError:
                raise SpiceParseError("subcircuit nesting too deep")
            except Exception as e:      # one bad line must not kill the deck
                self.nl.directives.append(f"# parse_error on {line!r}: {e}")
                self.warn(origin, f"could not parse ({type(e).__name__}: {e})", line)

    def _element(self, line, origin, prefix, portmap, scope, path):
        from circuitforge.core.component import Pin

        src_line = line
        line = _norm_assign(self._subst_braces(line, scope))
        toks = _split_tokens(line)
        if not toks:
            return
        ref = toks[0]
        tag = ref[0].upper()
        gref = prefix + ref

        def N(name):
            if name in portmap:
                return portmap[name]
            if not prefix or name in GROUND_ALIASES or name.lower() in ("0", "gnd") \
                    or name in self.globals:
                return name
            return prefix + name

        def V(tok):
            return self._value(tok, scope)

        def two(n1, n2, a, b):
            return [Pin(name=a, number=1, net=N(n1)), Pin(name=b, number=2, net=N(n2))]

        def pins(names, nets):
            return [Pin(name=nm, number=i + 1, net=N(nt))
                    for i, (nm, nt) in enumerate(zip(names, nets))]

        def need(n):
            if len(toks) < n:
                raise ValueError(f"expected at least {n - 1} fields")

        if tag in "RCL":
            from circuitforge.components.passive import Resistor, Capacitor, Inductor
            need(4)
            cls = {"R": Resistor, "C": Capacitor, "L": Inductor}[tag]
            vtok = toks[3]
            extra = toks[4:]
            if "=" in vtok and vtok.split("=", 1)[0].upper() in (tag, "R", "C", "L"):
                vtok = vtok.split("=", 1)[1]
            dev = cls(ref=gref, value=V(vtok), pins=two(toks[1], toks[2], "1", "2"))
            for k, v in _parse_assignments(extra):
                ku = k.upper()
                if ku == "IC" and tag == "C" and hasattr(dev, "initial_voltage"):
                    dev.initial_voltage = V(v)
                elif ku == "IC" and tag == "L" and hasattr(dev, "initial_current"):
                    dev.initial_current = V(v)
                else:
                    self.warn(origin, f"{gref}: parameter {k} ignored")
            leftovers = [t for t in extra if "=" not in t]
            if leftovers:
                self.warn(origin, f"{gref}: ignored fields {' '.join(leftovers)}")
            self._add(dev)
        elif tag == "K":
            from circuitforge.components.passive import MutualInductor
            need(4)
            dev = MutualInductor(ref=gref, inductor_a=prefix + toks[1],
                                 inductor_b=prefix + toks[2], k=V(toks[3]))
            self._add(dev)
        elif tag in "VI":
            need(3)
            self._add(self._source(gref, toks, N, V, origin, voltage=(tag == "V")))
        elif tag == "D":
            from circuitforge.components.active import Diode
            need(4)
            dev = Diode(ref=gref, value=toks[3], pins=two(toks[1], toks[2], "A", "K"))
            self._apply_model(dev, "D", toks[3], origin)
            self._warn_extra(origin, gref, toks[4:])
            self._add(dev)
        elif tag == "Q":
            from circuitforge.components.active import BJT
            need(5)
            model_idx = 4
            if len(toks) >= 6 and toks[4].lower() not in self.models \
                    and toks[5].lower() in self.models:
                model_idx = 5
                self.warn(origin, f"{gref}: substrate node {toks[4]} ignored")
            dev = BJT(ref=gref, value=toks[model_idx],
                      pins=pins(["C", "B", "E"], toks[1:4]))
            self._apply_model(dev, "Q", toks[model_idx], origin)
            self._warn_extra(origin, gref, toks[model_idx + 1:])
            self._add(dev)
        elif tag == "M":
            from circuitforge.components.active import MOSFET
            need(6)
            dev = MOSFET(ref=gref, value=toks[5],
                         pins=pins(["D", "G", "S", "B"], toks[1:5]))
            self._apply_model(dev, "M", toks[5], origin)
            rest = []
            for t in toks[6:]:
                if "=" in t:
                    k, v = t.split("=", 1)
                    if k.upper() in ("W", "L") and hasattr(dev, k.upper()):
                        setattr(dev, k.upper(), V(v))
                        continue
                rest.append(t)
            self._warn_extra(origin, gref, rest)
            self._add(dev)
        elif tag == "J":
            from circuitforge.components.active import JFET
            need(5)
            dev = JFET(ref=gref, value=toks[4], pins=pins(["D", "G", "S"], toks[1:4]))
            self._apply_model(dev, "J", toks[4], origin)
            self._warn_extra(origin, gref, toks[5:])
            self._add(dev)
        elif tag in "EG":
            from circuitforge.components.sources import VCVS, VCCS
            if len(toks) >= 4 and (toks[3].upper().startswith(("POLY", "VALUE", "TABLE"))
                                   or "=" in toks[3]):
                self.unparsed(origin, src_line, f"{gref}: POLY/VALUE/TABLE controlled "
                                                f"sources are not supported")
                return
            need(6)
            cls = VCVS if tag == "E" else VCCS
            dev = cls(ref=gref, value=V(toks[5]),
                      pins=pins(["out+", "out-", "in+", "in-"], toks[1:5]))
            self._warn_extra(origin, gref, toks[6:])
            self._add(dev)
        elif tag in "HF":
            from circuitforge.components.sources import CCVS, CCCS
            if len(toks) >= 4 and toks[3].upper().startswith("POLY"):
                self.unparsed(origin, src_line, f"{gref}: POLY controlled sources are "
                                                f"not supported")
                return
            need(5)
            gain = V(toks[4])
            cls = CCVS if tag == "H" else CCCS
            dev = cls(ref=gref, value=gain, pins=two(toks[1], toks[2], "out+", "out-"))
            gain_attr = "r_m" if tag == "H" else "beta"
            if hasattr(dev, gain_attr):
                setattr(dev, gain_attr, gain)
            if hasattr(dev, "sense_source"):
                dev.sense_source = prefix + toks[3]
            else:
                self.warn(origin, f"{gref}: simulator model has no sense_source; "
                                  f"controlling source {toks[3]} not linked")
            self._warn_extra(origin, gref, toks[5:])
            self._add(dev)
        elif tag == "X":
            self._subckt_instance(toks, src_line, origin, gref, N, scope, path)
        elif tag in _UNSUPPORTED_ELEMENTS:
            self.unparsed(origin, src_line,
                          f"{_UNSUPPORTED_ELEMENTS[tag]} ({tag}) elements are not supported")
        else:
            self.unparsed(origin, src_line, f"unknown element type {tag!r}")

    def _warn_extra(self, origin, ref, extra):
        if extra:
            self.warn(origin, f"{ref}: ignored fields {' '.join(extra)}")

    def _subckt_instance(self, toks, src_line, origin, gref, N, scope, path):
        args = [t for t in toks[1:] if t.lower() != "params:"]
        nodes = [t for t in args if "=" not in t]
        inst_params = _parse_assignments(args)
        if not nodes:
            self.unparsed(origin, src_line, f"{gref}: missing subcircuit name")
            return
        subname = nodes[-1]
        nodes = nodes[:-1]
        sc = self.subckts.get(subname.lower())
        if sc is None:
            self.unparsed(origin, src_line, f"{gref}: unknown subcircuit {subname!r}")
            return
        if len(nodes) != len(sc.ports):
            self.unparsed(origin, src_line,
                          f"{gref}: subcircuit {sc.name} has {len(sc.ports)} ports, "
                          f"instance connects {len(nodes)}")
            return
        if sc.name.lower() in path:
            self.unparsed(origin, src_line, f"{gref}: recursive subcircuit {sc.name}")
            return
        if len(path) >= MAX_SUBCKT_DEPTH:
            self.unparsed(origin, src_line, f"{gref}: subcircuit nesting too deep")
            return
        # parameter scope: globals < subckt defaults < instance params < body .param
        new_scope = dict(self.params)
        for k, v in sc.defaults:
            new_scope[k.lower()] = self._value(v, new_scope)
        for k, v in inst_params:
            if k.lower() not in {d[0].lower() for d in sc.defaults}:
                self.warn(origin, f"{gref}: parameter {k} is not declared by {sc.name}")
            new_scope[k.lower()] = self._value(v, scope)
        for k, v in sc.local_params:
            new_scope[k.lower()] = self._value(v, new_scope)
        portmap = {p: N(n) for p, n in zip(sc.ports, nodes)}
        self._instantiate(sc.body, prefix=gref + ".", portmap=portmap,
                          scope=new_scope, path=path + (sc.name.lower(),))

    # ---- independent sources ----
    def _source(self, ref, toks, N, V, origin, voltage):
        from circuitforge.core.component import Pin
        from circuitforge.components.sources import (
            VoltageSource, CurrentSource, SinSource, PulseSource, PWLSource, ExpSource)

        pins = [Pin(name="+", number=1, net=N(toks[1])),
                Pin(name="-", number=2, net=N(toks[2]))]
        rest = " ".join(toks[3:])
        funcs = list(_FUNC_RE.finditer(rest))
        remaining = _FUNC_RE.sub(" ", rest)
        if "(" in remaining or ")" in remaining:
            raise ValueError("unbalanced or unsupported source function")
        rtoks = _split_tokens(remaining)

        dc = None
        ac_mag = None
        ac_phase = 0.0
        i = 0

        def num(j):
            if j < len(rtoks):
                try:
                    return V(rtoks[j])
                except (ValueError, ArithmeticError, SyntaxError):
                    return None
            return None

        while i < len(rtoks):
            t = rtoks[i]
            u = t.upper()
            if u == "DC":
                v = num(i + 1)
                if v is None:
                    raise ValueError("DC keyword without a value")
                dc = v
                i += 2
            elif u.startswith("DC="):
                dc = V(t[3:])
                i += 1
            elif u == "AC":
                v = num(i + 1)
                ac_mag = 1.0 if v is None else v
                i += 1 if v is None else 2
                if v is not None:
                    p = num(i)
                    if p is not None:
                        ac_phase = p
                        i += 1
            elif u.startswith("AC="):
                ac_mag = V(t[3:])
                i += 1
            elif dc is None and num(i) is not None:
                dc = num(i)
                i += 1
            else:
                self.warn(origin, f"{ref}: ignored source field {t!r}")
                i += 1

        src = None
        if funcs:
            if len(funcs) > 1:
                self.warn(origin, f"{ref}: more than one time function; using the first")
            fname = funcs[0].group(1).upper()
            args = [V(a) for a in re.split(r"[\s,]+", funcs[0].group(2).strip()) if a]
            if not voltage:
                self.warn(origin, f"{ref}: {fname}() on a current source is not "
                                  f"supported; using its DC value")
                if dc is None:
                    dc = self._func_t0(fname, args)
            elif fname == "SIN":
                src = SinSource.from_args(ref, pins[0].net, pins[1].net, args)
            elif fname == "PULSE":
                src = PulseSource.from_args(ref, pins[0].net, pins[1].net, args)
            elif fname == "PWL":
                if len(args) < 2 or len(args) % 2:
                    raise ValueError("PWL needs time/value pairs")
                src = PWLSource.from_args(ref, pins[0].net, pins[1].net, args)
            elif fname == "EXP":
                src = self._exp_source(ExpSource, ref, args)
                src.pins = pins
            else:
                self.warn(origin, f"{ref}: {fname}() sources are not supported; "
                                  f"using the DC value")
                if dc is None:
                    dc = self._func_t0(fname, args)
            if src is not None:
                src.pins = pins
                if dc is not None and hasattr(src, "dc_value"):
                    src.dc_value = dc

        if src is None:
            cls = VoltageSource if voltage else CurrentSource
            val = 0.0 if dc is None else dc
            src = cls(ref=ref, value=val, pins=pins)
            if hasattr(src, "dc_value"):
                src.dc_value = val

        if ac_mag is not None:
            if voltage and not hasattr(src, "ac_magnitude"):
                self.warn(origin, f"{ref}: simulator source has no AC stimulus field")
            setattr(src, "ac_magnitude", float(ac_mag))
            setattr(src, "ac_phase", float(ac_phase))
        return src

    @staticmethod
    def _func_t0(fname, args):
        a = list(args) + [0.0] * 4
        if fname == "PWL":
            return a[1]
        return a[0]                 # SIN offset, PULSE v1, EXP v1, SFFM/AM offset

    @staticmethod
    def _exp_source(cls, ref, args):
        names = ["v1", "v2", "td1", "tau1", "td2", "tau2"]
        kw = {n: float(v) for n, v in zip(names, args)}
        return cls(ref=ref, **kw)


def write_spice(netlist, title=None):
    """Serialize a Netlist to a SPICE deck string."""
    lines = [title or netlist.name or "* circuitforge export"]
    for c in netlist.components:
        lines.append(c.to_spice())
    for d in netlist.directives:
        if not d.startswith("#"):
            lines.append(d)
    lines.append(".end")
    return "\n".join(lines) + "\n"
