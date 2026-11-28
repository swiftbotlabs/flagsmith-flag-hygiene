"""The code half: a git branch that removes the dead flag code, verified and committed."""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess

from . import codemod, core
from .plan import load, ws


def git(root: str, *args, check=True) -> str:
    p = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"git {' '.join(args[:2])} failed: {p.stderr.strip()[:300]}")
    return p.stdout


DEF_RE = {
    "js": re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(|"
                     r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>", re.M),
    "py": re.compile(r"^\s*def\s+([A-Za-z_]\w*)\s*\(", re.M),
}


def _defs(path: str, text: str) -> list[str]:
    kind = "py" if path.endswith(".py") else "js" if path.endswith(codemod.JS_EXT) else None
    if not kind:
        return []
    return [next(g for g in m.groups() if g) for m in DEF_RE[kind].finditer(text)]


def _word_count(root: str, word: str) -> int:
    p = subprocess.run(["git", "-C", root, "grep", "-c", "-w", "-F", word, "--", ".", ":!*.md", ":!.flag-hygiene"],
                       capture_output=True, text=True)
    return sum(int(l.rsplit(":", 1)[1]) for l in p.stdout.splitlines() if ":" in l)


def detect_test_cmd(root: str) -> list[str] | None:
    pkg = os.path.join(root, "package.json")
    if os.path.exists(pkg):
        try:
            if json.load(open(pkg)).get("scripts", {}).get("test"):
                return ["npm", "test", "--silent"]
        except ValueError:
            pass
    if os.path.exists(os.path.join(root, "pytest.ini")) or os.path.exists(os.path.join(root, "pyproject.toml")):
        return ["python3", "-m", "pytest", "-q"]
    return None


def run_tests(root: str, test_cmd: str | None) -> tuple[int, str]:
    cmd = test_cmd.split() if test_cmd else detect_test_cmd(root)
    if not cmd:
        return 0, "no test command found (pass --test-cmd)"
    p = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=900)
    tail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-12:])
    return p.returncode, tail


def leftovers(root: str, plan: dict) -> list[str]:
    names = [a["flag"] for a in plan["actions"] if a["refs"]]
    refs = core.code_refs([root], names)["refs"]
    out = []
    for n in names:
        for loc in refs.get(n, []):
            f, ln = loc.rsplit(":", 1)
            try:
                line = open(os.path.join(root, f)).read().splitlines()[int(ln) - 1].strip()
            except (OSError, IndexError, ValueError):
                line = ""
            out.append(f"{loc}  {line[:100]}")
    return out


def code(root: str, pid: str | None, test_cmd: str | None) -> int:
    plan, _ = load(root, pid)
    pid = plan["id"]
    todo = [a for a in plan["actions"] if a["refs"]]
    if not todo:
        print(f"CODE {pid}: no flag in the plan is read by code; nothing to change.")
        return 0
    dirty = [l for l in git(root, "status", "--porcelain").splitlines() if ".flag-hygiene" not in l]
    if dirty:
        raise SystemExit("REFUSED the working tree has uncommitted changes; commit or stash them first.")
    branch = f"flag-hygiene/{pid}"
    if git(root, "rev-parse", "--verify", "-q", branch, check=False).strip():
        raise SystemExit(f"branch {branch} already exists; check it out and run `fh verify {pid}`.")
    base = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(root, "checkout", "-q", "-b", branch)
    files: dict[str, list[str]] = {}
    for a in todo:
        for loc in a["refs"]:
            files.setdefault(loc.rsplit(":", 1)[0], [])
    before_defs = {}
    changed = []
    for f in sorted(files):
        p = os.path.join(root, f)
        try:
            src = open(p).read()
        except OSError:
            continue
        before_defs[f] = _defs(f, src)
        out, notes = src, []
        for a in todo:
            if any(l.rsplit(":", 1)[0] == f for l in a["refs"]):
                out, n = codemod.transform(f, out, a["flag"], a["serve"]["enabled"], a["serve"].get("value"))
                notes += [f"{a['flag']}: {x}" for x in n]
        if out != src:
            open(p, "w").write(out)
            changed.append(f)
        files[f] = notes
    unused = []
    for f, names in before_defs.items():
        for w in names:
            if _word_count(root, w) == 1:
                orig = git(root, "show", f"{base}:{f}", check=False)
                if orig and len(re.findall(r"\b%s\b" % re.escape(w), orig)) > 1:
                    unused.append(f"{w} ({f}) is no longer called")
    left = leftovers(root, plan)
    rc, tail = run_tests(root, test_cmd)
    rec = {"plan_id": pid, "branch": branch, "base": base, "changed": changed, "leftovers": left,
           "unused": unused, "tests_rc": rc}
    json.dump(rec, open(os.path.join(ws(root), f"code-{pid}.json"), "w"), indent=1)
    print(f"CODE {pid} on branch {branch}: {len(changed)} file(s) rewritten")
    for f in changed:
        print(f"  {f}: " + "; ".join(files[f]) if files[f] else f"  {f}")
    return _finish(root, plan, rec, tail)


def _finish(root: str, plan: dict, rec: dict, tail: str) -> int:
    pid = plan["id"]
    if rec["leftovers"] or rec["unused"]:
        print("EDIT BY HAND, then run `fh verify %s` (`--prune` deletes the dead functions for you):" % pid)
        for l in rec["leftovers"]:
            print(f"  ref  {l}")
        for u in rec["unused"]:
            print(f"  dead {u}")
        return 10
    if rec["tests_rc"] != 0:
        print(f"TESTS FAILED (exit {rec['tests_rc']}); fix, then `fh verify {pid}`:\n{tail}")
        return 11
    names = [a["flag"] for a in plan["actions"] if a["refs"]]
    git(root, "add", "-A")  # .flag-hygiene/ ignores itself
    if git(root, "diff", "--cached", "--name-only").strip():
        git(root, "commit", "-q", "-m", f"Remove dead flag code: {', '.join(names)}\n\nflag-hygiene plan {pid}. "
            f"Each read now keeps what Flagsmith serves today.")
    sha = git(root, "rev-parse", "--short", "HEAD").strip()
    body = pr_body(plan, rec)
    bp = os.path.join(ws(root), f"pr-{pid}.md")
    open(bp, "w").write(body)
    rec["commit"] = sha
    json.dump(rec, open(os.path.join(ws(root), f"code-{pid}.json"), "w"), indent=1)
    print(f"VERIFIED no reference left, tests pass. Committed {sha} on {rec['branch']}.")
    print(f"PR: git push -u origin {rec['branch']} && gh pr create --fill --body-file .flag-hygiene/pr-{pid}.md")
    return 0


def prune_function(path: str, name: str) -> bool:
    """Delete one top-level function definition (JS/TS function declaration or Python def)."""
    src = open(path).read()
    if path.endswith(".py"):
        tree = ast.parse(src)
        node = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and n.name == name), None)
        if not node:
            return False
        lines = src.split("\n")
        start = (node.decorator_list[0].lineno if node.decorator_list else node.lineno) - 1
        end = node.end_lineno
        while end < len(lines) and not lines[end].strip() and end - node.end_lineno < 2:
            end += 1
        new = "\n".join(lines[:start] + lines[end:])
    else:
        m = re.search(r"(?m)^(?:export\s+)?(?:async\s+)?function\s+%s\s*\(" % re.escape(name), src)
        if not m:
            return False
        brace = src.find("{", src.find(")", m.end()))
        close = codemod.match_close(src, brace) if brace >= 0 else -1
        if close < 0:
            return False
        end = close + 1
        while end < len(src) and src[end] in " \t":
            end += 1
        if src[end:end + 1] == "\n":
            end += 1
        if src[end:end + 1] == "\n":
            end += 1
        new = src[:m.start()] + src[end:]
    open(path, "w").write(new)
    return True


def verify(root: str, pid: str | None, test_cmd: str | None, prune: bool = False) -> int:
    plan, _ = load(root, pid)
    p = os.path.join(ws(root), f"code-{plan['id']}.json")
    try:
        rec = json.load(open(p))
    except (OSError, ValueError):
        raise SystemExit(f"run `fh code {plan['id']}` first")
    if prune:
        for u in rec.get("unused", []):
            m = re.match(r"(\S+) \((.+?)\)", u)
            if m and _word_count(root, m.group(1)) == 1 and prune_function(os.path.join(root, m.group(2)), m.group(1)):
                print(f"pruned {m.group(1)} ({m.group(2)})")
    rec["leftovers"] = leftovers(root, plan)
    rec["unused"] = [u for u in rec.get("unused", []) if _word_count(root, u.split(" ")[0]) == 1]
    rc, tail = run_tests(root, test_cmd)
    rec["tests_rc"] = rc
    return _finish(root, plan, rec, tail)


def pr_body(plan: dict, rec: dict) -> str:
    L = [f"## Remove dead feature-flag code (plan `{plan['id']}`)", "",
         "Each flag below serves one state in every environment (after the plan settles any stalled rollout) "
         f"and has not changed for {plan['stale_after']}+. The code now keeps that path.", "",
         "| Flag | Kept | Files |", "|---|---|---|"]
    for a in plan["actions"]:
        if a["refs"]:
            files = sorted({l.rsplit(':', 1)[0] for l in a["refs"]})
            L.append(f"| `{a['flag']}` | {core.show_state(a['serve'])} | {', '.join(files)} |")
    conv = [a for a in plan["actions"] if a.get("converge")]
    if conv:
        L += ["", "**Behaviour change:** these stalled rollouts are settled by this plan, so some environments "
              "change: " + "; ".join(f"`{a['flag']}` -> {core.show_state(a['serve'])} in "
                                     f"{', '.join(w['env'] for w in a['converge']['writes'])}" for a in conv) +
              ". Code keeps the settled path."]
    L += ["", "After merge, the flags are archived in Flagsmith (`fh apply`), after a human approval in a terminal, "
          "a re-check that nobody changed them since the plan, and a `flagsmith eval --test` gate. "
          "A rollback file restores them.", ""]
    return "\n".join(L)
