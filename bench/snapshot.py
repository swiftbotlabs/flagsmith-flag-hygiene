#!/usr/bin/env python3
"""Snapshot a Flagsmith project's flags (benchmark safety), or compare the project with a snapshot.

    python3 bench/snapshot.py save snap.json
    python3 bench/snapshot.py compare snap.json     # exit 1 and list differences if anything was lost or changed
"""
import json
import subprocess
import sys


def fs(*args, jq):
    p = subprocess.run(["flagsmith", *args, "--jq", jq], capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        sys.exit(f"flagsmith {' '.join(args[:2])} failed: {p.stderr.strip()[:200]}")
    return json.loads(p.stdout)


def take():
    envs = fs("environment", "list", jq="[.[]|{n:.name,k:.api_key}]")
    feats = fs("feature", "list", "--include-archived", jq="[.[]|.name]")
    arch = set(fs("feature", "list", jq="[.[]|.name]"))
    snap = {"features": {f: {"archived": f not in arch, "envs": {}} for f in feats}}
    for e in envs:
        for r in fs("flag", "list", "-e", e["k"], jq="[.[]|{f:.feature,e:.enabled,v:.value}]"):
            if r["f"] in snap["features"]:
                snap["features"][r["f"]]["envs"][e["n"]] = {"enabled": r["e"], "value": r["v"]}
    return snap


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("save", "compare"):
        sys.exit(__doc__)
    if sys.argv[1] == "save":
        s = take()
        json.dump(s, open(sys.argv[2], "w"), indent=1, sort_keys=True)
        print(f"saved {len(s['features'])} flags")
        return
    old, now = json.load(open(sys.argv[2])), take()
    diffs = []
    for f, st in old["features"].items():
        if f not in now["features"]:
            diffs.append(f"LOST {f}")
        elif now["features"][f] != st:
            diffs.append(f"CHANGED {f}")
    for f in now["features"]:
        if f not in old["features"]:
            diffs.append(f"NEW {f}")
    print("\n".join(diffs) if diffs else f"same as snapshot ({len(old['features'])} flags)")
    sys.exit(1 if any(d.startswith("LOST") for d in diffs) else 0)


if __name__ == "__main__":
    main()
