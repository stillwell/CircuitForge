"""Minimal S-expression reader/writer used by the KiCAD format support.

We treat values as either tokens (str/int/float) or nested lists. Strings
containing whitespace or special chars are quoted with double quotes.
"""

import re


class SExprError(ValueError):
    pass


_TOKEN_RE = re.compile(r'\s+|\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+')


def parse(text, max_depth=10_000):
    """Parse text into a nested list. Returns the first top-level form.

    Iterative (no recursion), so deeply nested input cannot raise
    RecursionError; nesting deeper than `max_depth` raises SExprError.
    """
    stack = []
    result = None
    have_result = False
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise SExprError(f"unparseable at offset {pos}")
        tok = m.group()
        pos = m.end()
        if tok.isspace():
            continue
        if have_result:
            break                       # only the first top-level form
        if tok == "(":
            if len(stack) >= max_depth:
                raise SExprError("nesting too deep")
            stack.append([])
        elif tok == ")":
            if not stack:
                raise SExprError("unexpected closing paren")
            done = stack.pop()
            if stack:
                stack[-1].append(done)
            else:
                result, have_result = done, True
        else:
            atom = _decode(tok)
            if stack:
                stack[-1].append(atom)
            else:
                result, have_result = atom, True
    if stack:
        raise SExprError("missing closing paren")
    if not have_result:
        raise SExprError("unexpected EOF")
    return result


_ESCAPE_RE = re.compile(r'\\(["\\])')


def _unescape(body):
    """Undo only \\" and \\\\ escapes; everything else (UTF-8 included) is kept."""
    return _ESCAPE_RE.sub(lambda m: m.group(1), body)


def _decode(tok):
    if len(tok) >= 2 and tok.startswith('"') and tok.endswith('"'):
        return _unescape(tok[1:-1])
    try:
        return int(tok)
    except ValueError:
        pass
    try:
        return float(tok)
    except ValueError:
        pass
    return tok


def dump(node, indent=0):
    if isinstance(node, list):
        inner = " ".join(dump(x) for x in node)
        return f"({inner})"
    if isinstance(node, str):
        if not node or re.search(r'[\s()"]', node):
            return '"' + node.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return node
    if isinstance(node, bool):
        return "yes" if node else "no"
    if isinstance(node, float):
        return f"{node:g}"
    return str(node)


def dump_pretty(node, level=0):
    pad = "  " * level
    if not isinstance(node, list):
        return pad + dump(node)
    if not node:
        return pad + "()"
    head, *rest = node
    if all(not isinstance(x, list) for x in rest):
        return pad + dump(node)
    out = [pad + "(" + dump(head)]
    for r in rest:
        out.append(dump_pretty(r, level + 1))
    out.append(pad + ")")
    return "\n".join(out)
