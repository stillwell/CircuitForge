"""SI unit prefix parsing and formatting.

``parse_value`` follows SPICE (ngspice) number syntax:

* Scale letters are case-insensitive: ``T`` (1e12), ``G`` (1e9),
  ``MEG`` (1e6), ``K`` (1e3), ``M`` (1e-3, *milli*, as in SPICE),
  ``MIL`` (25.4e-6), ``U`` / ``µ`` (1e-6), ``N`` (1e-9), ``P`` (1e-12),
  ``F`` (1e-15).  So ``100N`` is 1e-7 and ``1Meg`` is 1e6.
* Lower-case ``a`` (1e-18), ``z`` and ``y`` are also accepted (not SPICE;
  kept for compatibility). Upper-case ``A`` is read as the unit "amps".
* Anything after the scale letter is a unit name and is ignored, so
  ``10uF``, ``4.7kOhm`` and ``5V`` all work.  A trailing decimal point
  (``5.``) is accepted.
* Resistor-code ("R notation", IEC 60062) values such as ``4k7`` (4700),
  ``2R2`` (2.2), ``R47`` (0.47), ``1M5`` (1.5e6) and ``4n7`` (4.7e-9) are
  accepted.  In this notation the letter is the decimal point and the
  case-sensitive IEC meaning applies (``M`` = mega, ``m`` = milli),
  because nobody writes ``1M5`` meaning 1.5 milli.
"""

import re

SI_PREFIXES = {
    "y": 1e-24, "z": 1e-21, "a": 1e-18, "f": 1e-15, "p": 1e-12,
    "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3,
    "":  1.0,
    "k": 1e3, "meg": 1e6, "g": 1e9, "t": 1e12, "p_big": 1e15,
}

# Case-insensitive SPICE scale factors (matched after lower-casing).
_SPICE_SCALE = {
    "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "mil": 25.4e-6,
    "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "n": 1e-9,
    "p": 1e-12, "f": 1e-15,
}
# Lower-case only extras (so that "1A" stays one amp).
_LOWER_ONLY = {"a": 1e-18, "z": 1e-21, "y": 1e-24}

# IEC 60062 R-notation letters (case-sensitive).
_RKM = {
    "R": 1.0, "r": 1.0, "E": 1.0,
    "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12,
    "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "U": 1e-6,
    "n": 1e-9, "N": 1e-9, "p": 1e-12, "P": 1e-12, "f": 1e-15,
}

_NUM_RE = re.compile(
    r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(.*)$", re.DOTALL)
_RKM_RE = re.compile(
    r"^([+-]?)(\d*)([RrEkKMGTmuµμUnNpPf])(\d+)([A-Za-zΩµμ%/_°]*)$")
_UNIT_RE = re.compile(r"^[A-Za-zΩµμ%/_°]*$")


def parse_value(text):
    """Parse a value string like '4.7k', '100nF', '1MEG', '2.2u' to a float.

    Returns the numerical value (units stripped). Raises ValueError on bad input.
    """
    if isinstance(text, bool):
        raise ValueError("cannot parse a boolean as a value")
    if isinstance(text, (int, float)):
        return float(text)
    if text is None:
        raise ValueError("cannot parse None as a value")
    s = str(text).strip()
    if not s:
        raise ValueError("empty value")

    # R notation first: "4k7", "2R2", "R47". A plain number never matches
    # (the letter must be followed by digits), and "1e3" is excluded
    # because 'e' is not an R-notation letter (only 'E', see below).
    m = _RKM_RE.match(s)
    if m and not (m.group(3) == "E" and m.group(2)):
        sign, whole, letter, frac, _unit = m.groups()
        if whole or letter in "Rr":
            val = float(f"{whole or '0'}.{frac}") * _RKM[letter]
            return -val if sign == "-" else val

    m = _NUM_RE.match(s)
    if not m:
        raise ValueError(f"cannot parse value: {text!r}")
    num, rest = m.groups()
    base = float(num)
    rest = rest.strip()
    if not rest:
        return base
    low = rest.lower()
    for key in ("meg", "mil"):
        if low.startswith(key):
            unit = rest[len(key):]
            if not _UNIT_RE.match(unit):
                raise ValueError(f"cannot parse value: {text!r}")
            return base * _SPICE_SCALE[key]
    ch = rest[0]
    unit = rest[1:]
    if ch in _LOWER_ONLY and _UNIT_RE.match(unit):
        return base * _LOWER_ONLY[ch]
    if ch.lower() in _SPICE_SCALE and _UNIT_RE.match(unit):
        return base * _SPICE_SCALE[ch.lower()]
    if _UNIT_RE.match(rest):
        return base           # bare unit name, e.g. "5V", "10Ohm", "1A"
    raise ValueError(f"cannot parse value: {text!r}")


_ENG_SUFFIXES = [
    (1e12, "T"), (1e9, "G"), (1e6, "Meg"), (1e3, "k"),
    (1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"),
    (1e-12, "p"), (1e-15, "f"),
]


def format_value(x, precision=3):
    """Format a float in engineering notation with SI suffix."""
    if x == 0:
        return "0"
    ax = abs(x)
    for factor, suffix in _ENG_SUFFIXES:
        if ax >= factor:
            return f"{x / factor:.{precision}g}{suffix}"
    return f"{x:.{precision}g}"
