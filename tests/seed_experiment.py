#!/usr/bin/env python3
"""Set up the demo A/B tests in a real Flagsmith project, following Flagsmith's coding-agent guide
(docs.flagsmith.com/experimentation/set-up-with-a-coding-agent), all through the Flagsmith CLI.

    FLAGSMITH_PROJECT=<id> python3 tests/seed_experiment.py [--env Production]

Creates, if missing, per experiment: a multivariate flag with a keyed variant, an occurrence metric,
an experiment (50/50, 100% of identities), and starts it. Prints ids only. Traffic comes from
tests/simulate_traffic.py.
"""
import argparse
import json
import subprocess
import sys

EXPERIMENTS = [
    {"flag": "checkout_cta", "variant": "buy_now", "event": "checkout_click",
     "name": "Checkout button copy", "metric": "Checkout clicks",
     "hypothesis": "Saying 'Buy now' instead of 'Checkout' on the cart button gets more shoppers to click through to checkout."},
    {"flag": "search_placeholder", "variant": "examples", "event": "search_submitted",
     "name": "Search box placeholder", "metric": "Searches",
     "hypothesis": "A placeholder with example queries gets more shoppers to search."},
]


def fs(*args, jq=None, stdin=None, check=True):
    cmd = ["flagsmith", *args] + (["--jq", jq] if jq else [])
    p = subprocess.run(cmd, capture_output=True, text=True, input=stdin)
    if check and p.returncode != 0:
        sys.exit(f"flagsmith {' '.join(args[:3])} failed: {p.stderr.strip()[:400]}")
    return p.stdout.strip()


def post(path, body, jq=".id"):
    return fs("api", path, "-X", "POST", "--input", "-", jq=jq, stdin=json.dumps(body))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="Production")
    a = ap.parse_args()
    envs = {e["n"]: e["k"] for e in json.loads(fs("environment", "list", jq="[.[]|{n:.name,k:.api_key}]"))}
    key = envs[a.env]
    existing = set(json.loads(fs("feature", "list", "--include-archived", jq="[.[]|.name]")))
    exps = json.loads(fs("api", f"api/v1/environments/{key}/experiments/",
                         jq="[.results[]|{id,name,status,f:.feature.name}]"))
    for x in EXPERIMENTS:
        if x["flag"] not in existing:
            fs("feature", "create", x["flag"], "--value", "control", "--enabled",
               "--description", f"A/B test: {x['name']}")
            fs("feature", "variant", "add", x["flag"], "--value", x["variant"], "--key", x["variant"], "--weight", "0")
        f = json.loads(fs("feature", "get", x["flag"], "--json"))
        fid = f["id"]
        opt = next(v["id"] for v in f.get("variants") or f.get("multivariate_options") or []
                   if v.get("key") == x["variant"])
        found = next((e for e in exps if e["f"] == x["flag"] and e["status"] == "running"), None)
        if found:
            print(f"{x['flag']}: experiment {found['id']} already running")
            continue
        # back to control everywhere before a new run (a finished run leaves the winner served, maybe archived)
        fs("feature", "update", x["flag"], "--unarchive", check=False)
        for k in envs.values():
            fs("flag", "update", x["flag"], "-e", k, "--enable", "--value", "control", "--type", "string",
               "--weight", f"{x['variant']}=0", "--yes")
        runs = sum(1 for e in exps if e["f"] == x["flag"])
        name = x["name"] if not runs else f"{x['name']} (run {runs + 1})"
        metrics = json.loads(fs("api", f"api/v1/environments/{key}/experiment-metrics/",
                                jq="[(.results // .)[]|{id,name}]"))
        mid = next((m["id"] for m in metrics if m["name"] == x["metric"]), None) or post(f"api/v1/environments/{key}/experiment-metrics/",
                   {"name": x["metric"], "aggregation": "occurrence", "direction": "up",
                    "definition": {"version": 1, "event": x["event"]}})
        xid = post(f"api/v1/environments/{key}/experiments/", {
            "feature": fid, "name": name, "hypothesis": x["hypothesis"],
            "metrics": [{"metric": int(mid), "expected_direction": "increase"}],
            "experiment_rollout": {"enabled": True, "rollout_percentage": 100,
                                   "feature_state_value": {"type": "string", "value": "control"},
                                   "multivariate_feature_state_values": [
                                       {"multivariate_feature_option": opt, "percentage_allocation": 50}]}})
        status = post(f"api/v1/environments/{key}/experiments/{xid}/start/", {}, jq=".status")
        print(f"{x['flag']}: feature {fid}, variant {opt}, metric {mid}, experiment {xid}: {status}")


if __name__ == "__main__":
    main()
