"""Deterministic removal of feature-flag reads from source code.

Given a flag and the state Flagsmith serves for it everywhere (enabled + value),
rewrite each read so the code behaves exactly as it does today, with no flag:

  JS/TS   if (flags.isFeatureEnabled('f')) {A} else {B}  ->  A        (or B when off)
          flags.isFeatureEnabled('f') ? A : B              ->  A        (or B)
          flags.getFeatureValue('f') ?? 75                 ->  50       (the served value)
          { f: true, ... } stub entries in tests            ->  line removed
  Python  if flags.is_feature_enabled("f"): ... else: ...  ->  kept block (ast based)
          a if flags.is_feature_enabled("f") else b        ->  a        (or b)
          flags.get_feature_value("f")                     ->  served value literal
  CI      flagsmith eval f --test && ./deploy.sh            ->  ./deploy.sh (flag on)

Anything it can't prove safe is left alone and reported, so the agent only looks
at the lines that need judgement. Stdlib only.
"""
from __future__ import annotations

import ast
import json
import re

BOOL_CALLS = ("isFeatureEnabled", "hasFeature", "is_feature_enabled", "isEnabled", "is_enabled")
VALUE_CALLS = ("getFeatureValue", "getValue", "get_feature_value", "get_value")
JS_EXT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
PY_EXT = (".py",)
CI_EXT = (".yml", ".yaml", ".sh")
# one stub value: a scalar, or a flat (...) / [...] / {...} group
STUB_VALUE = r"(?:[^,{}()\[\]\n]*|\([^()\n]*\)|\[[^\[\]\n]*\]|\{[^{}\n]*\})"


def _q(name: str) -> str:
    return r"""(?:'%s'|"%s"|`%s`)""" % ((re.escape(name),) * 3)


def bool_call_re(name: str) -> re.Pattern:
    return re.compile(r"[A-Za-z_$][\w$.]*\.(?:%s)\(\s*%s\s*\)" % ("|".join(BOOL_CALLS), _q(name)))


def value_call_re(name: str) -> re.Pattern:
    return re.compile(r"[A-Za-z_$][\w$.]*\.(?:%s)\(\s*%s\s*\)" % ("|".join(VALUE_CALLS), _q(name)))


# --------------------------------------------------------------------------- JS scanning
def _skip_string(src: str, i: int) -> int:
    q = src[i]
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if q == "`" and c == "$" and i + 1 < len(src) and src[i + 1] == "{":
            i = match_close(src, i + 1) + 1
            continue
        if c == q:
            return i + 1
        i += 1
    return i


def _skip_comment(src: str, i: int) -> int:
    if src.startswith("//", i):
        j = src.find("\n", i)
        return len(src) if j < 0 else j
    if src.startswith("/*", i):
        j = src.find("*/", i + 2)
        return len(src) if j < 0 else j + 2
    return i


def match_close(src: str, i: int) -> int:
    """src[i] is ( [ or {; return index of its matching closer (or -1)."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack = [pairs[src[i]]]
    i += 1
    while i < len(src):
        c = src[i]
        if c in "'\"`":
            i = _skip_string(src, i)
            continue
        if src.startswith("//", i) or src.startswith("/*", i):
            i = _skip_comment(src, i)
            continue
        if c in pairs:
            stack.append(pairs[c])
        elif c in ")]}":
            if not stack or c != stack[-1]:
                return -1
            stack.pop()
            if not stack:
                return i
        i += 1
    return -1


def _skip_ws(src: str, i: int) -> int:
    while i < len(src):
        if src[i].isspace():
            i += 1
        elif src.startswith("//", i) or src.startswith("/*", i):
            i = _skip_comment(src, i)
        else:
            break
    return i


def _statement_end(src: str, i: int) -> int:
    """End (exclusive) of a single non-block statement starting at i."""
    j = i
    while j < len(src):
        c = src[j]
        if c in "'\"`":
            j = _skip_string(src, j)
            continue
        if c in "([{":
            k = match_close(src, j)
            if k < 0:
                return -1
            j = k + 1
            continue
        if c == ";":
            return j + 1
        if c == "\n":
            return j
        j += 1
    return j


def _parse_branch(src: str, i: int):
    """Return (start, end, inner_start, inner_end, is_block) of the statement at i."""
    if src[i] == "{":
        k = match_close(src, i)
        if k < 0:
            return None
        return i, k + 1, i + 1, k, True
    if re.match(r"if\b", src[i:]):
        r = parse_if(src, i)
        if not r:
            return None
        return i, r["end"], i, r["end"], False
    e = _statement_end(src, i)
    if e < 0:
        return None
    return i, e, i, e, False


def parse_if(src: str, i: int):
    """src[i:] starts with `if`. Returns spans for cond / then / else."""
    m = re.match(r"if\s*\(", src[i:])
    if not m:
        return None
    po = i + m.end() - 1
    pc = match_close(src, po)
    if pc < 0:
        return None
    t = _parse_branch(src, _skip_ws(src, pc + 1))
    if not t:
        return None
    end = t[1]
    j = _skip_ws(src, end)
    els = None
    if re.match(r"else\b", src[j:]):
        b = _parse_branch(src, _skip_ws(src, j + 4))
        if not b:
            return None
        els = b
        end = b[1]
    return {"start": i, "cond": (po + 1, pc), "then": t, "else": els, "end": end}


def _line_start(src: str, i: int) -> int:
    return src.rfind("\n", 0, i) + 1


def _indent_of(src: str, i: int) -> str:
    ls = _line_start(src, i)
    m = re.match(r"[ \t]*", src[ls:])
    return m.group(0)


def _reindent(text: str, base: str) -> str:
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    ind = min(len(re.match(r"[ \t]*", l).group(0)) for l in lines if l.strip())
    out = [(base + l[ind:]) if l.strip() else "" for l in lines]
    out[0] = out[0][len(base):]  # first line continues at the `if` position
    return "\n".join(out)


def _simplify_cond(c: str) -> str:
    s = c.strip()
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"^\((.*)\)$", r"\1", s) if _balanced_outer(s) else s
        s = re.sub(r"!\s*true\b", "false", s)
        s = re.sub(r"!\s*false\b", "true", s)
        s = re.sub(r"^true\s*&&\s*", "", s)
        s = re.sub(r"\s*&&\s*true$", "", s)
        s = re.sub(r"^false\s*\|\|\s*", "", s)
        s = re.sub(r"\s*\|\|\s*false$", "", s)
        s = re.sub(r"^false\s*&&.*$", "false", s, flags=re.S) if "||" not in s else s
        s = re.sub(r"^true\s*\|\|.*$", "true", s, flags=re.S) if "&&" not in s else s
        s = s.strip()
    return s


def _balanced_outer(s: str) -> bool:
    return s.startswith("(") and match_close(s, 0) == len(s) - 1


def js_literal(value, quote: str = "'") -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    s = str(value)
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return s
    if quote == "'":
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return json.dumps(s)


def _first_quote(src: str) -> str:
    return "'" if src.count("'") >= src.count('"') else '"'


def _drop_unreachable_js(src: str, p: int) -> tuple[str, bool]:
    """Statements after an inlined `return` up to the enclosing `}` can never run: drop them."""
    i = p
    while i < len(src):
        c = src[i]
        if c in "'\"`":
            i = _skip_string(src, i)
            continue
        if src.startswith("//", i) or src.startswith("/*", i):
            i = _skip_comment(src, i)
            continue
        if c in "([{":
            k = match_close(src, i)
            if k < 0:
                return src, False
            i = k + 1
            continue
        if c == "}":
            break
        if c in ")]":
            return src, False
        i += 1
    else:
        return src, False
    seg = src[p:i]
    if not seg.strip():
        return src, False
    ls = _line_start(src, i)
    tail_indent = src[ls:i] if not src[ls:i].strip() else ""
    return src[:p] + "\n" + tail_indent + src[i:], True


MARK = "/*fh*/"
LIT = r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|-?\d+(?:\.\d+)?|true|false|null"""


def _lit_value(tok: str):
    if tok in ("true", "false"):
        return tok == "true"
    if tok == "null":
        return None
    if tok[0] in "'\"":
        return tok[1:-1].replace("\\'", "'").replace('\\"', '"')
    return float(tok)


def _fold(src: str) -> str:
    """Fold comparisons and negations that involve an inlined (marked) literal."""
    pat1 = re.compile(re.escape(MARK) + r"(%s)\s*(===|!==|==|!=)\s*(%s)" % (LIT, LIT))
    pat2 = re.compile(r"(%s)\s*(===|!==|==|!=)\s*" % LIT + re.escape(MARK) + r"(%s)" % LIT)
    neg = re.compile(r"!\s*" + re.escape(MARK) + r"(true|false)\b")
    for _ in range(50):
        prev = src

        def cmp(m):
            eq = _lit_value(m.group(1)) == _lit_value(m.group(3))
            return MARK + ("true" if eq == (m.group(2) in ("===", "==")) else "false")
        src = pat1.sub(cmp, src)
        src = pat2.sub(cmp, src)
        src = neg.sub(lambda m: MARK + ("false" if m.group(1) == "true" else "true"), src)
        src = re.sub(r"!\s*\(\s*" + re.escape(MARK) + r"(true|false)\s*\)",
                     lambda m: MARK + ("false" if m.group(1) == "true" else "true"), src)
        if src == prev:
            return src
    return src


def _ternary_end(src: str, q: int):
    """src[q] is the `?` of a ternary: return (colon, end) of its branches, or None."""
    i, nest, colon = q + 1, 0, -1
    while i < len(src):
        ch = src[i]
        if ch in "'\"`":
            i = _skip_string(src, i)
            continue
        if ch in "([{":
            k = match_close(src, i)
            if k < 0:
                return None
            i = k + 1
            continue
        if ch == "?" and not src.startswith("??", i) and not src.startswith("?.", i):
            nest += 1
        elif ch == ":":
            if nest == 0:
                colon = i
                break
            nest -= 1
        i += 1
    if colon < 0:
        return None
    i = colon + 1
    while i < len(src):
        ch = src[i]
        if ch in "'\"`":
            i = _skip_string(src, i)
            continue
        if ch in "([{":
            k = match_close(src, i)
            if k < 0:
                return None
            i = k + 1
            continue
        if ch in ",;)]}" or (ch == "\n" and src[colon + 1:i].strip()):
            break
        i += 1
    return colon, i


def transform_js(src: str, flag: str, enabled: bool, value) -> tuple[str, list[str]]:
    notes: list[str] = []
    q = _first_quote(src)
    call = bool_call_re(flag)
    vcall = value_call_re(flag)
    xcall = re.compile(r"[A-Za-z_$][\w$.]*\.getExperimentFlag\(\s*%s\s*(?:,[^()]*)?\)\s*\??\.value" % _q(flag))
    vlit = MARK + js_literal(value, q)
    # 1. inline every read as a marked literal
    src, n1 = re.subn(vcall.pattern + r"(\s*(\?\?|\|\|)\s*([\w.$]+|'[^']*'|\"[^\"]*\"))?", lambda m: vlit, src)
    src, n2 = xcall.subn(lambda m: vlit, src)
    src, n3 = call.subn(lambda m: MARK + ("true" if enabled else "false"), src)
    if n1 + n2:
        notes.append(f"inlined value {js_literal(value, q)} x{n1 + n2}")
    src = _fold(src)
    # 2. if-statements whose condition holds a marked literal
    for _ in range(200):
        changed = False
        for m in re.finditer(r"\bif\s*\(", src):
            r = parse_if(src, m.start())
            if not r:
                continue
            c0, c1 = r["cond"]
            cond = src[c0:c1]
            if MARK not in cond:
                continue
            new_cond = _simplify_cond(cond.replace(MARK, ""))
            if new_cond not in ("true", "false"):
                src = src[:c0] + new_cond + src[c1:]
                notes.append(f"condition simplified to `{new_cond[:40]}`")
                changed = True
                break
            keep = r["then"] if new_cond == "true" else r["else"]
            base = _indent_of(src, r["start"])
            if keep is None:
                ls = _line_start(src, r["start"])
                le = src.find("\n", r["end"])
                le = len(src) if le < 0 else le + 1
                if src[ls:r["start"]].strip() == "" and src[r["end"]:le].strip() == "":
                    src = src[:ls] + src[le:]
                else:
                    src = src[:r["start"]] + src[r["end"]:]
            else:
                _, _, i0, i1, is_block = keep
                body = src[i0:i1]
                repl = _reindent(body, base) if is_block else body.strip()
                if not repl:
                    ls = _line_start(src, r["start"])
                    le = src.find("\n", r["end"])
                    le = len(src) if le < 0 else le + 1
                    src = src[:ls] + src[le:]
                else:
                    src = src[:r["start"]] + repl + src[r["end"]:]
                    last = repl.rstrip().splitlines()[-1].strip() if repl.strip() else ""
                    if is_block and re.match(r"(return|throw)\b", last) and r["else"] is None:
                        src, cut = _drop_unreachable_js(src, r["start"] + len(repl))
                        if cut:
                            notes.append("removed code made unreachable")
            notes.append("if-block resolved")
            changed = True
            break
        if not changed:
            break
    # 3. ternaries on a marked literal
    tern = re.compile(re.escape(MARK) + r"(true|false)\s*\?(?![?.])")
    for _ in range(100):
        m = tern.search(src)
        if not m:
            break
        qpos = m.end() - 1
        span = _ternary_end(src, qpos)
        if not span:
            notes.append("ternary not understood; left as is")
            break
        colon, end = span
        kept = (src[qpos + 1:colon] if m.group(1) == "true" else src[colon + 1:end]).strip()
        src = src[:m.start()] + kept + src[end:]
        notes.append("ternary resolved")
    # 4. anything left keeps its literal
    left = src.count(MARK)
    src = src.replace(MARK, "")
    if left and n3:
        notes.append(f"inlined literal x{left}")
    # 5. object-literal stub entries (tests): `flag: true,` on a line of its own
    src, n = re.subn(r"(?m)^[ \t]*(?:%s|%s)\s*:\s*%s,?[ \t]*(?://[^\n]*)?\n" % (_q(flag), re.escape(flag), STUB_VALUE), "", src)
    if n:
        notes.append(f"removed {n} stub entr{'y' if n == 1 else 'ies'}")
    return src, notes


# --------------------------------------------------------------------------- Python
def _py_is_read(node, flag: str, names) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in names
            and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == flag)


def _py_value_read(node, flag: str) -> bool:
    if _py_is_read(node, flag, VALUE_CALLS):
        return True
    return (isinstance(node, ast.Attribute) and node.attr == "value"
            and _py_is_read(node.value, flag, ("get_experiment_flag",)))


def _py_static(node, flag: str, enabled: bool, value):
    """True/False when `node` is decided by the flag's served state alone, else None."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _py_static(node.operand, flag, enabled, value)
        return None if inner is None else not inner
    if _py_is_read(node, flag, BOOL_CALLS):
        return bool(enabled)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
        left, right = node.left, node.comparators[0]
        if _py_value_read(left, flag) and isinstance(right, ast.Constant):
            const = right.value
        elif _py_value_read(right, flag) and isinstance(left, ast.Constant):
            const = left.value
        else:
            return None
        eq = value == const
        return eq if isinstance(node.ops[0], ast.Eq) else not eq
    return None


def _dedent_lines(lines: list[str], base: str) -> list[str]:
    nz = [l for l in lines if l.strip()]
    if not nz:
        return []
    ind = min(len(l) - len(l.lstrip()) for l in nz)
    return [(base + l[ind:]) if l.strip() else "" for l in lines]


def _following_siblings(tree, target):
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            seq = getattr(node, field, None)
            if isinstance(seq, list) and target in seq:
                return seq[seq.index(target) + 1:]
    return []


def py_literal(value) -> str:
    if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
        return value
    return repr(value)


def transform_py(src: str, flag: str, enabled: bool, value) -> tuple[str, list[str]]:
    notes: list[str] = []
    for _ in range(200):
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            notes.append(f"python parse error line {e.lineno}; left as is")
            return src, notes
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and _py_static(node.test, flag, enabled, value) is not None:
                target = node
                break
            if isinstance(node, ast.IfExp) and _py_static(node.test, flag, enabled, value) is not None:
                target = node
                break
        if target is None:
            break
        lines = src.split("\n")
        take_body = _py_static(target.test, flag, enabled, value)
        if isinstance(target, ast.IfExp):
            kept = ast.get_source_segment(src, target.body if take_body else target.orelse)
            whole = ast.get_source_segment(src, target)
            # replace exact span using line/col offsets
            l0, c0, l1, c1 = target.lineno - 1, target.col_offset, target.end_lineno - 1, target.end_col_offset
            pre = "\n".join(lines[:l0]) + ("\n" if l0 else "") + lines[l0][:c0]
            post = lines[l1][c1:] + ("\n" if l1 + 1 < len(lines) else "") + "\n".join(lines[l1 + 1:])
            # drop wrapping parens if the ternary was parenthesised alone
            src = pre + kept + post
            notes.append("ternary resolved")
            del whole
            continue
        base = lines[target.lineno - 1][:target.col_offset]
        if take_body:
            seg = lines[target.body[0].lineno - 1: target.body[-1].end_lineno]
            if target.body[0].lineno == target.lineno:  # `if x: stmt` on one line
                seg = [ast.get_source_segment(src, target.body[0])]
            new = _dedent_lines(seg, base)
        elif target.orelse:
            first = target.orelse[0]
            if len(target.orelse) == 1 and isinstance(first, ast.If) and \
                    lines[first.lineno - 1].lstrip().startswith("elif"):
                seg = lines[first.lineno - 1: first.end_lineno]
                seg[0] = seg[0].replace("elif", "if", 1)
                new = seg
            else:
                seg = lines[first.lineno - 1: target.orelse[-1].end_lineno]
                new = _dedent_lines(seg, base)
        else:
            new = []
        before, after = lines[:target.lineno - 1], lines[target.end_lineno:]
        if take_body and not target.orelse and isinstance(target.body[-1], (ast.Return, ast.Raise)):
            sib = _following_siblings(tree, target)
            if sib:
                n_drop = sib[-1].end_lineno - target.end_lineno
                after = after[n_drop:]
                notes.append("removed code made unreachable")
        if not new:
            # keep the enclosing block valid
            prev = before[-1] if before else ""
            nxt = next((l for l in after if l.strip()), "")
            if prev.rstrip().endswith(":") and (len(nxt) - len(nxt.lstrip())) <= len(prev) - len(prev.lstrip()):
                new = [base + "pass"]
        src = "\n".join(before + new + after)
        notes.append("if-block resolved")
    vcall = re.compile(r"[A-Za-z_][\w.]*\.(?:%s)\(\s*%s\s*\)|[A-Za-z_][\w.]*\.get_experiment_flag\(\s*%s[^()]*\)\.value"
                       % ("|".join(VALUE_CALLS), _q(flag), _q(flag)))
    src, n = vcall.subn(py_literal(value), src)
    if n:
        notes.append(f"inlined value {py_literal(value)} x{n}")
    call = re.compile(r"(not\s+)?[A-Za-z_][\w.]*\.(?:%s)\(\s*%s\s*\)" % ("|".join(BOOL_CALLS), _q(flag)))
    src, n = call.subn(lambda mm: str((not enabled) if mm.group(1) else enabled), src)
    if n:
        notes.append(f"inlined {enabled} x{n}")
    src, n = re.subn(r"(?m)^[ \t]*%s\s*:\s*%s,?[ \t]*(#[^\n]*)?\n" % (_q(flag), STUB_VALUE), "", src)
    if n:
        notes.append(f"removed {n} stub entr{'y' if n == 1 else 'ies'}")
    return src, notes


# --------------------------------------------------------------------------- CI / shell
def transform_ci(src: str, flag: str, enabled: bool, value) -> tuple[str, list[str]]:
    notes = []
    pat = re.compile(r"flagsmith\s+(?:eval|evaluate)\s+%s\s+--test\s*&&\s*" % re.escape(flag))
    if enabled:
        src, n = pat.subn("", src)
        if n:
            notes.append(f"removed always-passing `flagsmith eval {flag} --test` gate x{n}")
    elif pat.search(src):
        notes.append(f"gate `flagsmith eval {flag} --test` never passes: the gated step is dead; review by hand")
    return src, notes


def transform(path: str, src: str, flag: str, enabled: bool, value) -> tuple[str, list[str]]:
    if path.endswith(JS_EXT):
        return transform_js(src, flag, enabled, value)
    if path.endswith(PY_EXT):
        return transform_py(src, flag, enabled, value)
    if path.endswith(CI_EXT):
        return transform_ci(src, flag, enabled, value)
    return src, []
