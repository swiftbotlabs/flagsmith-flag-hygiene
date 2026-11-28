#!/usr/bin/env python3
"""Create the demo flags (demo-app/flagsmith-seed.json) in a real Flagsmith project with the CLI.

    FLAGSMITH_PROJECT=<id> python3 tests/seed_live.py [--reset]

Uses the CLI's own credentials. Environments that the project lacks are skipped.
--reset unarchives and restores flags that already exist, so the demo can be re-run.
"""
import json
import os
import subprocess
import sys

SEED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "demo-app", "flagsmith-seed.json")


def fs(*args, jq=None, check=True):
    cmd = ["flagsmith", *args] + (["--jq", jq] if jq else [])
    p = subprocess.run(cmd, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.exit(f"flagsmith {' '.join(args[:3])} failed: {p.stderr.strip()[:300]}")
    return p.stdout.strip()


def main():
    seed = json.load(open(SEED))
    pid = os.environ["FLAGSMITH_PROJECT"]
    envs = {e["n"]: e["k"] for e in json.loads(fs("environment", "list", jq="[.[]|{n:.name,k:.api_key}]"))}
    existing = set(json.loads(fs("feature", "list", "--include-archived", jq="[.[]|.name]")))
    tags = {t["label"]: t["id"] for t in json.loads(fs("api", f"api/v1/projects/{pid}/tags/", jq="[.results[]|{label,id}]"))}
    for t in seed.get("tags", []):
        if t["label"] not in tags:
            out = fs("api", f"api/v1/projects/{pid}/tags/", "-F", f"label={t['label']}", "-F",
                     f"is_permanent={'true' if t.get('is_permanent') else 'false'}", "-f", "color=#e5484d",
                     "-F", f"project={pid}", jq=".id")
            tags[t["label"]] = int(out)
    archived = existing - set(json.loads(fs("feature", "list", jq="[.[]|.name]")))
    current = {env: {r["f"]: (bool(r["e"]), r["v"]) for r in
                     json.loads(fs("flag", "list", "-e", key, jq="[.[]|{f:.feature,e:.enabled,v:.value}]"))}
               for env, key in envs.items()}
    for f in seed["features"]:
        if f.get("variants"):
            continue  # A/B tests: tests/seed_experiment.py
        base = f["states"]["*"]
        if f["name"] not in existing:
            args = ["feature", "create", f["name"], "--description", f.get("description", "")]
            if base.get("value") is not None:
                args += ["--value", str(base["value"])]
            if base.get("enabled"):
                args += ["--enabled"]
            fs(*args)
        elif f["name"] in archived:
            fs("feature", "update", f["name"], "--unarchive", check=False)
        for env, key in envs.items():
            st = f["states"].get(env, base)
            if current[env].get(f["name"]) == (bool(st["enabled"]), st.get("value")):
                continue  # already in its demo state: leave its last-changed time alone
            args = ["flag", "update", f["name"], "-e", key, "--enable" if st["enabled"] else "--disable"]
            if st.get("value") is not None:
                args += ["--value", str(st["value"]), "--type", "integer" if isinstance(st["value"], int) else "string"]
            fs(*args, "--yes")
        if f.get("tags") and f["name"] not in existing:
            fid = fs("feature", "get", f["name"], jq=".id")
            body = json.dumps({"tags": [tags[t] for t in f["tags"]]})
            p = subprocess.run(["flagsmith", "api", f"api/v1/projects/{pid}/features/{fid}/", "-X", "PATCH",
                                "--input", "-", "--jq", ".tags"], input=body, capture_output=True, text=True)
            if p.returncode != 0:
                sys.exit(f"tagging {f['name']} failed: {p.stderr.strip()[:300]}")
        print(f"seeded {f['name']}")
    print(f"done: {len(seed['features'])} flags in {len(envs)} environments")


if __name__ == "__main__":
    main()
