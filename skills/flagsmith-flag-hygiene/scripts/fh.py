#!/usr/bin/env python3
"""fh: flag hygiene for Flagsmith, driven by the Flagsmith CLI.

  fh scan     [--stale-after 30d] [--repo PATH]...   read-only inventory
  fh plan     [--only a,b] [--resolve flag=finish|abandon|<env>]   dry-run plan (plan.json + plan.md)
  fh approve  <id>       a person, in a terminal, approves the plan
  fh code     [<id>]     branch + codemod + tests + commit (no Flagsmith writes)
  fh verify   [<id>]     re-check after hand edits, then commit
  fh apply    <id> [--dry-run]   gated Flagsmith writes (converge, archive)
  fh rollback <id>       restore the pre-apply snapshot

Output is kept short on purpose: it goes into an agent's context.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fhlib import cli, codestep, core, plan as planmod  # noqa: E402


def repo_root() -> str:
    p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("Run fh inside the git repository whose flags you are cleaning.")
    return p.stdout.strip()


def policy(root: str) -> dict:
    p = os.path.join(root, ".flag-hygiene.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except ValueError:
        raise SystemExit(".flag-hygiene.json is not valid JSON")


def do_scan(root: str, a) -> dict:
    pol = policy(root)
    ctx = core.context()
    stale = a.stale_after or pol.get("stale_after") or f"{ctx['project_stale_days']}d"
    inv = core.flagsmith_inventory(ctx)
    repos = [root] + [os.path.abspath(r) for r in (a.repo or pol.get("repos") or [])]
    code = core.code_refs(repos, list(inv["features"]))
    rows = core.classify(inv, code, core.parse_age(stale), expect_differs=set(pol.get("expect_differs") or []))
    scan = {"project": ctx, "stale_after": stale, "repos": repos,
            "envs": [{"name": e["n"], "key": e["k"]} for e in inv["envs"]], "rows": rows}
    with open(os.path.join(planmod.ws(root), "scan.json"), "w") as fh:
        json.dump(scan, fh, indent=1)
    return scan


def print_scan(scan: dict, next_line: bool = True):
    env_names = [e["name"] for e in scan["envs"]]
    rows = scan["rows"]
    n = sum(1 for r in rows if r["verdict"] != "MISSING")
    print(f"{scan['project']['project']} · {len(env_names)} envs ({','.join(env_names)}) · {n} flags · "
          f"stale after {scan['stale_after']}")
    order = {"STALE": 0, "ORPHAN": 1, "EXPERIMENT": 2, "DRIFT": 3, "MISSING": 4, "KEEP": 5}
    w = max([len(r["flag"]) for r in rows] + [4])
    for r in sorted(rows, key=lambda r: (order[r["verdict"]], r["flag"])):
        v = r["verdict"]
        if v in ("STALE", "ORPHAN"):
            extra = f"{core.show_state(r['serve']):<10} idle {r['idle']:<5} refs {len(r['refs'])}"
        elif v == "DRIFT":
            short = {n: n[:3] for n in env_names}
            extra = " ".join(f"{short[k]}={core.show_state(s)}" for k, s in r["envs"].items()) + \
                    f"  idle {r['idle']} refs {len(r['refs'])}"
        elif v == "MISSING":
            extra = f"{r['why']}: {', '.join(r['refs'][:2])}"
        elif v == "EXPERIMENT":
            extra = f"{r['why']}  refs {len(r['refs'])}"
        else:
            extra = r["why"]
        print(f"{'A/B' if v == 'EXPERIMENT' else v:<7} {r['flag']:<{w}}  {extra}")
    if not next_line:
        return
    drift = [r["flag"] for r in rows if r["verdict"] == "DRIFT"]
    tip = f" --resolve {drift[0]}=finish|abandon" if drift else ""
    if any(r["verdict"] in ("STALE", "ORPHAN", "DRIFT", "EXPERIMENT") for r in rows):
        print(f"NEXT fh plan{tip}")
    else:
        print("NEXT nothing to clean")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fh", description="Flag hygiene for Flagsmith")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--stale-after")
    s.add_argument("--repo", action="append")
    s.add_argument("--json", action="store_true")
    p = sub.add_parser("plan")
    p.add_argument("--only")
    p.add_argument("--resolve", action="append", default=[])
    p.add_argument("--stale-after")
    p.add_argument("--repo", action="append")
    p.add_argument("--no-scan", action="store_true", help="don't repeat the scan lines")
    for name in ("approve", "apply", "rollback"):
        x = sub.add_parser(name)
        x.add_argument("id")
        if name == "apply":
            x.add_argument("--dry-run", action="store_true")
    for name in ("code", "verify"):
        x = sub.add_parser(name)
        x.add_argument("id", nargs="?")
        x.add_argument("--test-cmd")
        if name == "verify":
            x.add_argument("--prune", action="store_true", help="delete the functions `fh code` listed as dead")
    a = ap.parse_args(argv)
    root = repo_root()
    cli.LOG_PATH = os.path.join(planmod.ws(root), "calls.log")
    try:
        if a.cmd == "scan":
            scan = do_scan(root, a)
            if a.json:
                print(json.dumps([{k: r[k] for k in ("flag", "verdict", "why")} for r in scan["rows"]]))
            else:
                print_scan(scan)
            return 0
        if a.cmd == "plan":
            scan = do_scan(root, a)
            resolve = {}
            for r in a.resolve:
                if "=" not in r:
                    raise SystemExit("--resolve takes flag=finish|abandon|<environment>")
                k, v = r.split("=", 1)
                resolve[k.strip()] = v.strip()
            only = {x.strip() for x in a.only.split(",")} if a.only else None
            pl = planmod.build(scan, only, resolve)
            pj, pm = planmod.write(pl, root)
            if not a.no_scan:
                print_scan(scan, next_line=False)
            acts = pl["actions"]
            prod = sum(1 for x in acts for w in (x.get("converge") or {}).get("writes", []) if planmod.is_prod(w["env"]))
            print(f"PLAN {pl['id']}: archive {len(acts)} flag(s), remove code for "
                  f"{sum(1 for x in acts if x['refs'])} ({sum(len(x['refs']) for x in acts)} refs), "
                  f"{prod} Production flag change(s). DRY RUN: nothing changed.")
            for x in acts:
                print(f"  {x['flag']}: {x['kind'].replace(',', '+')} -> serves {core.show_state(x['serve'])}")
            for d in pl["decide"]:
                print(f"  DECIDE {d['flag']}: finish = {d['finish']}; abandon = {d['abandon']} "
                      f"(re-plan with --resolve {d['flag']}=finish|abandon)")
            print(f"Plan: {os.path.relpath(pm, root)}")
            if acts:
                print(f"STOP. Show the user the plan and ask them to approve it. Flagsmith writes also need "
                      f"`fh approve {pl['id']}` run by them in their own terminal. Code changes: fh code {pl['id']}")
            return 0
        if a.cmd == "approve":
            return planmod.approve(root, a.id)
        if a.cmd == "code":
            return codestep.code(root, a.id, a.test_cmd)
        if a.cmd == "verify":
            return codestep.verify(root, a.id, a.test_cmd, prune=a.prune)
        if a.cmd == "apply":
            return planmod.apply(root, a.id, a.dry_run)
        if a.cmd == "rollback":
            return planmod.rollback(root, a.id)
    except planmod.Refused as e:
        print(str(e))
        return 4
    except cli.CliError as e:
        print(f"ERROR {e}")
        return 5
    return 2


if __name__ == "__main__":
    sys.exit(main())
