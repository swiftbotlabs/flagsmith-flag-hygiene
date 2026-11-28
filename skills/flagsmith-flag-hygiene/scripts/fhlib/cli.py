"""Runs the Flagsmith CLI. Every Flagsmith read and write in this skill goes through here.

- Uses --json/--jq so only the fields we need come back.
- Never passes credentials on the command line; the CLI reads them from its own
  keychain or FLAGSMITH_* variables.
- Redacts anything key-shaped from error text before it is shown.
- Logs each call (args, exit code, bytes) to .flag-hygiene/calls.log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

KEYISH = re.compile(r"\b(ser\.[A-Za-z0-9_\-]+|[A-Za-z0-9]{6,}\.[A-Za-z0-9_\-]{16,}|Api-Key\s+\S+|Bearer\s+\S+|Token\s+\S+)")
MAX_OUT = 8 * 1024 * 1024
LOG_PATH = None
WRITE_SUBCOMMANDS = {("feature", "update"), ("feature", "create"), ("feature", "delete"), ("flag", "update"),
                     ("flag", "enable"), ("flag", "disable"), ("flag", "delete")}


class CliError(RuntimeError):
    def __init__(self, args, rc, err):
        self.rc = rc
        super().__init__(f"flagsmith {' '.join(args[:3])} failed (exit {rc}): {redact(err)[:400]}")


def is_write(args: list[str]) -> bool:
    if tuple(args[:2]) in WRITE_SUBCOMMANDS:
        return True
    if args[:1] == ["api"]:
        for i, a in enumerate(args):
            if a in ("-F", "-f", "--field", "--raw-field", "--input") or a.startswith(("--field=", "--raw-field=")):
                return True
            if a in ("-X", "--method") and i + 1 < len(args) and args[i + 1].upper() != "GET":
                return True
            if a.startswith(("-X", "--method=")) and a not in ("-X",) and not a.upper().endswith("GET"):
                return True
    return False


def redact(s: str) -> str:
    return KEYISH.sub("[redacted]", s or "")


def binary() -> str:
    b = os.environ.get("FH_FLAGSMITH_BIN") or shutil.which("flagsmith")
    if not b:
        raise SystemExit("flagsmith CLI not found. Install v2+: brew install Flagsmith/tap/flagsmith "
                         "(or curl -fsSL https://get.flagsmith.com | sh, or npm i -g @flagsmith/cli)")
    return b


def _log(args, rc, nbytes, dt):
    if not LOG_PATH:
        return
    try:
        with open(LOG_PATH, "a") as fh:
            fh.write(json.dumps({"t": round(time.time(), 3), "args": args, "rc": rc, "bytes": nbytes,
                                 "ms": int(dt * 1000)}) + "\n")
    except OSError:
        pass


def run(args: list[str], jq: str | None = None, check: bool = True, timeout: int = 60,
        allow_write: bool = False) -> tuple[int, str]:
    """Run `flagsmith <args>`; returns (exit code, stdout)."""
    if is_write(args) and not allow_write:
        # Only apply.py/rollback.py may write, and only after their gates pass.
        raise PermissionError(f"refusing write `flagsmith {' '.join(args[:2])}` outside the gated apply path")
    cmd = [binary(), *args]
    if jq is not None:
        cmd += ["--jq", jq]
    env = dict(os.environ)
    env.setdefault("FLAGSMITH_NO_INPUT", "1")
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        _log(args, -1, 0, time.time() - t0)
        raise CliError(args, -1, f"timed out after {timeout}s")
    out = p.stdout[:MAX_OUT]
    _log(args, p.returncode, len(p.stdout), time.time() - t0)
    if check and p.returncode != 0:
        raise CliError(args, p.returncode, p.stderr or p.stdout)
    return p.returncode, out


def json_of(args: list[str], jq: str, timeout: int = 60):
    _, out = run(args, jq=jq, timeout=timeout)
    out = out.strip()
    return json.loads(out) if out else None


def api_all(path: str, jq_rows: str, timeout: int = 60) -> list:
    """GET a paginated Admin API list through `flagsmith api`, projecting each page with jq."""
    rows: list = []
    sep = "&" if "?" in path else "?"
    nxt = f"{path}{sep}page_size=999"
    for _ in range(50):
        page = json_of(["api", nxt], "if type==\"array\" then {n:null,r:(%s)} else {n:.next,r:(.results|%s)} end"
                       % (jq_rows, jq_rows), timeout=timeout)
        rows.extend(page.get("r") or [])
        n = page.get("n")
        if not n:
            return rows
        m = re.search(r"(api/v1/.*)$", n)
        if not m:
            raise CliError(["api", path], 0, "unexpected pagination link")
        nxt = m.group(1)
    raise CliError(["api", path], 0, "pagination did not end")


def version() -> str:
    _, out = run(["--version"], check=True)
    return out.strip().split()[-1] if out.strip() else "?"
