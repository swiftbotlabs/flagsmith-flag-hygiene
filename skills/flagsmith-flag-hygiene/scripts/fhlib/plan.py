"""Plan, human approval, apply and rollback.

Safety model
  1. `plan` is read-only. The plan id is the sha256 of the plan's content.
  2. `approve` only works from an interactive terminal: a person types the plan
     id. An agent's shell has no TTY, so it cannot approve its own plan.
  3. `apply` refuses unless: the plan file still hashes to its id, a matching
     approval exists (< 24 h old), the code no longer reads the flags, every
     flag is still in the state the plan recorded, and `flagsmith eval --test`
     agrees with that state in every environment.
  4. The rollback file is written before the first write. Writes stop at the
     first error.
"""
from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys

from . import cli, core

APPROVAL_TTL = dt.timedelta(hours=24)
PROD_RE = re.compile(r"prod|live", re.I)


class Refused(SystemExit):
    pass


def ws(root: str) -> str:
    d = os.path.join(root, ".flag-hygiene")
    os.makedirs(d, exist_ok=True)
    gi = os.path.join(d, ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w") as fh:
            fh.write("*\n")
    return d


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def plan_id(plan: dict) -> str:
    body = {k: v for k, v in plan.items() if k not in ("id", "created")}
    return hashlib.sha256(canonical(body)).hexdigest()[:12]


def file_sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def is_prod(env_name: str) -> bool:
    return bool(PROD_RE.search(env_name))


def _target_for(choice: str, row: dict, env_names: list[str]):
    if choice in ("finish", "abandon"):
        if choice == "finish":
            src = next((n for n in env_names if row["envs"][n]["enabled"]), env_names[0])
        else:
            src = next((n for n in reversed(env_names) if is_prod(n)), env_names[-1])
    else:
        src = next((n for n in env_names if n.lower() == choice.lower()), None)
        if not src:
            raise SystemExit(f"--resolve {row['flag']}={choice}: no environment named {choice!r}")
    return src, dict(row["envs"][src])


def build(scan: dict, only: set | None, resolve: dict) -> dict:
    env_names = [e["name"] for e in scan["envs"]]
    actions, keep, decide, missing = [], [], [], []
    for r in scan["rows"]:
        name, v = r["flag"], r["verdict"]
        if only and name not in only and v != "MISSING":
            if v in ("STALE", "ORPHAN", "DRIFT"):
                keep.append({"flag": name, "why": "not selected"})
            continue
        if v == "MISSING":
            missing.append({"flag": name, "refs": r["refs"][:5]})
        elif v == "KEEP":
            keep.append({"flag": name, "why": r["why"]})
        elif v == "ORPHAN":
            actions.append({"flag": name, "id": r["id"], "kind": "archive", "serve": r["serve"],
                            "before": r["envs"], "refs": []})
        elif v == "STALE":
            actions.append({"flag": name, "id": r["id"], "kind": "remove-code,archive", "serve": r["serve"],
                            "before": r["envs"], "refs": r["refs"]})
        elif v == "EXPERIMENT":
            d = r["decision"]
            if name in resolve:
                raise Refused(f"REFUSED {name} is an A/B test. fh ships only the winner Flagsmith's result supports "
                              f"and never picks one ({d['why']}).")
            if not d["winner"]:
                keep.append({"flag": name, "why": "A/B test: " + d["why"]})
                continue
            x = r["experiment"]
            serve = r["serve"]
            zero = [o["k"] for o in x["options"]]
            writes = [{"env": n, "enabled": serve["enabled"], "value": serve["value"], "zero": zero} for n in env_names]
            kind = "conclude,remove-code,archive" if r["refs"] else "conclude,archive"
            actions.append({"flag": name, "id": r["id"], "kind": kind, "serve": serve, "before": r["envs"],
                            "refs": r["refs"], "weights": weights_of(name, scan["envs"]),
                            "conclude": {"env": x["env"], "env_key": x["env_key"], "experiment": x["id"],
                                         "winner": d["winner"], "option": d["option"], "why": d["why"]},
                            "converge": {"from": "experiment", "choice": d["winner"], "writes": writes}})
        elif v == "DRIFT":
            choice = resolve.get(name)
            if not choice:
                fin = _target_for("finish", r, env_names)
                ab = _target_for("abandon", r, env_names)
                decide.append({"flag": name, "envs": r["envs"],
                               "finish": f"{fin[0]} ({core.show_state(fin[1])}) everywhere",
                               "abandon": f"{ab[0]} ({core.show_state(ab[1])}) everywhere"})
                continue
            src, target = _target_for(choice, r, env_names)
            writes = [{"env": n, **target} for n in env_names if core.state_key(r["envs"][n]) != core.state_key(target)]
            kind = "converge,remove-code,archive" if r["refs"] else "converge,archive"
            actions.append({"flag": name, "id": r["id"], "kind": kind, "serve": target, "before": r["envs"],
                            "refs": r["refs"], "converge": {"from": src, "choice": choice, "writes": writes}})
    plan = {"schema": 1, "project": scan["project"], "stale_after": scan["stale_after"],
            "envs": scan["envs"], "actions": actions, "keep": keep, "decide": decide, "missing": missing}
    plan["id"] = plan_id(plan)
    plan["created"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return plan


def weights_of(flag: str, envs: list) -> dict:
    """Variant weights per environment (part of the rollback snapshot)."""
    out = {}
    for e in envs:
        rows = cli.json_of(["flag", "get", flag, "-e", e["key"]], "[(.variants // [])[]|{k:.key,w:.weight}]") or []
        out[e["name"]] = {r["k"]: r["w"] for r in rows}
    return out


def _weights_arg(w: dict) -> list[str]:
    return ["--weight", ",".join(f"{k}={float(v):g}" for k, v in sorted(w.items()))] if w else []


def commands(plan: dict) -> list[list[str]]:
    """The exact Flagsmith CLI writes `apply` will run, in order."""
    pid = str(plan["project"]["project_id"])
    key = {e["name"]: e["key"] for e in plan["envs"]}
    out = []
    for a in plan["actions"]:
        c = a.get("conclude")
        if c:
            body = ["-F", "rollout_decision=variant", "-F", f"rollout_variant={c['option']}"] if c["option"] \
                else ["-F", "rollout_decision=control"]
            out.append(["api", f"api/v1/environments/{c['env_key']}/experiments/{c['experiment']}/complete/", *body])
        for w in (a.get("converge") or {}).get("writes", []):
            c = ["flag", "update", a["flag"], "--project", pid, "-e", key[w["env"]],
                 "--enable" if w["enabled"] else "--disable"]
            if w.get("value") is not None:
                c += ["--value", str(w["value"]).lower() if isinstance(w["value"], bool) else str(w["value"]),
                      "--type", _vtype(w["value"])]
            c += _weights_arg({k: 0 for k in w.get("zero") or []})
            out.append(c + ["--yes"])
    for a in plan["actions"]:
        out.append(["feature", "update", a["flag"], "--project", pid, "--archive"])
    return out


def _vtype(v) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    return "string"


def write(plan: dict, root: str) -> tuple[str, str]:
    d = ws(root)
    pj = os.path.join(d, f"plan-{plan['id']}.json")
    with open(pj, "w") as fh:
        json.dump(plan, fh, indent=1, sort_keys=True)
    pm = os.path.join(d, f"plan-{plan['id']}.md")
    with open(pm, "w") as fh:
        fh.write(render_md(plan))
    with open(os.path.join(d, "latest"), "w") as fh:
        fh.write(plan["id"] + "\n")
    return pj, pm


def render_md(plan: dict) -> str:
    env_names = [e["name"] for e in plan["envs"]]
    L = [f"# Flag hygiene plan `{plan['id']}`", "",
         f"Project **{plan['project']['project']}** · environments {', '.join(env_names)} · "
         f"stale after {plan['stale_after']} · created {plan['created']}", ""]
    if plan["actions"]:
        L += ["## Changes", "", "| Flag | Action | Serves after | Code refs |", "|---|---|---|---|"]
        for a in plan["actions"]:
            L.append(f"| `{a['flag']}` | {a['kind'].replace(',', ' + ')} | {core.show_state(a['serve'])} | {len(a['refs'])} |")
        for a in plan["actions"]:
            if a.get("conclude"):
                L.append(f"\nA/B test `{a['flag']}` in {a['conclude']['env']}: {a['conclude']['why']} "
                         f"(rule: >= {core.WIN_AT:.0%} chance to win, >= {core.MIN_USERS} users per arm). "
                         "Completing an experiment can't be undone; rollback restores values and weights.")
        L += ["", "## Flagsmith writes (need your approval)", ""]
        prod = [w for a in plan["actions"] for w in (a.get("converge") or {}).get("writes", []) if is_prod(w["env"])]
        if prod:
            L.append(f"**Production changes:** {len(prod)}. " + ", ".join(
                f"`{a['flag']}` -> {core.show_state(w)} in {w['env']}" for a in plan["actions"]
                for w in (a.get("converge") or {}).get("writes", []) if is_prod(w["env"])))
            L.append("")
        L.append("Archiving is project-wide, so it touches Production. Archived flags keep serving their last state.")
        L += ["", "```"] + ["flagsmith " + " ".join(c) for c in commands(plan)] + ["```", ""]
        L += ["## Code", "", "The cleanup branch keeps exactly what each flag serves today:", ""]
        for a in plan["actions"]:
            if a["refs"]:
                L.append(f"- `{a['flag']}` keeps the **{core.show_state(a['serve'])}** path: " + ", ".join(a["refs"][:8]))
        L.append("")
    if plan["decide"]:
        L += ["## Needs a decision (stalled rollouts)", ""]
        for d in plan["decide"]:
            L.append(f"- `{d['flag']}`: " + ", ".join(f"{n}={core.show_state(s)}" for n, s in d["envs"].items()) +
                     f". **finish** = {d['finish']}; **abandon** = {d['abandon']}. "
                     f"Re-plan with `--resolve {d['flag']}=finish|abandon`.")
        L.append("")
    if plan["keep"]:
        L += ["## Kept", ""] + [f"- `{k['flag']}`: {k['why']}" for k in plan["keep"]] + [""]
    if plan["missing"]:
        L += ["## Read in code but not in Flagsmith", ""] + \
             [f"- `{m['flag']}` at {', '.join(m['refs'])} (the SDK default is served)" for m in plan["missing"]] + [""]
    L += ["## Approve", "", f"In your own terminal: `fh approve {plan['id']}`", ""]
    return "\n".join(L)


def load(root: str, pid: str | None) -> tuple[dict, str]:
    d = ws(root)
    if not pid:
        try:
            pid = open(os.path.join(d, "latest")).read().strip()
        except OSError:
            raise SystemExit("No plan yet. Run `fh plan` first.")
    if not re.fullmatch(r"[0-9a-f]{12}", pid or ""):
        raise SystemExit(f"bad plan id {pid!r}")
    path = os.path.join(d, f"plan-{pid}.json")
    try:
        with open(path) as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        raise SystemExit(f"plan {pid} not found in {d}")
    if plan_id(plan) != pid or plan.get("id") != pid:
        raise Refused(f"REFUSED plan-{pid}.json was edited after it was made (hash mismatch). Re-run `fh plan`.")
    return plan, path


# --------------------------------------------------------------------------- approval
def _tty():
    if os.environ.get("FH_TEST_FORCE_NO_TTY") == "1":
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    try:
        return _Tty()
    except OSError:
        return None


class _Tty:
    """The controlling terminal: where a person, not a pipe, answers."""

    def __init__(self):
        self.r = open("/dev/tty", "r")
        self.w = open("/dev/tty", "w")

    def write(self, s):
        self.w.write(s)

    def flush(self):
        self.w.flush()

    def readline(self):
        self.w.flush()
        return self.r.readline()

    def fileno(self):
        return self.r.fileno()


def approve(root: str, pid: str) -> int:
    plan, path = load(root, pid)
    tty = _tty()
    if tty is None:
        print(f"REFUSED approval needs a person at an interactive terminal. Ask the user to run, in their own "
              f"terminal:  cd {os.path.abspath(root)} && fh approve {pid}")
        return 3
    if not plan["actions"]:
        tty.write("Nothing to approve: the plan makes no changes.\n")
        return 0
    tty.write(f"\nPlan {pid} for project {plan['project']['project']} will run these Flagsmith writes:\n")
    for c in commands(plan):
        tty.write("  flagsmith " + " ".join(c) + "\n")
    prod = sum(1 for a in plan["actions"] for w in (a.get("converge") or {}).get("writes", []) if is_prod(w["env"]))
    tty.write(f"Production flag changes: {prod}. Archives: {len(plan['actions'])} (project-wide).\n")
    tty.write("Type the plan id to approve, anything else to cancel: ")
    tty.flush()
    answer = tty.readline().strip()
    if answer != pid:
        tty.write("Not approved.\n")
        return 1
    rec = {"plan_id": pid, "plan_sha256": file_sha(path), "by": getpass.getuser(),
           "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "via": "tty:" + os.ttyname(tty.fileno())}
    with open(os.path.join(ws(root), f"approval-{pid}.json"), "w") as fh:
        json.dump(rec, fh)
    tty.write(f"Approved {pid}. The agent can now run: fh apply {pid}\n")
    return 0


def check_approval(root: str, pid: str, path: str):
    ap = os.path.join(ws(root), f"approval-{pid}.json")
    try:
        with open(ap) as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        raise Refused(f"REFUSED plan {pid} is not approved. A person must run `fh approve {pid}` in a terminal.")
    if rec.get("plan_sha256") != file_sha(path) or rec.get("plan_id") != pid:
        raise Refused(f"REFUSED the approval is for a different plan. Re-approve {pid}.")
    at = dt.datetime.strptime(rec["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    if dt.datetime.now(dt.timezone.utc) - at > APPROVAL_TTL:
        raise Refused(f"REFUSED the approval for {pid} is older than 24 h. Re-plan and re-approve.")
    return rec


# --------------------------------------------------------------------------- apply
def code_clean(root: str, plan: dict) -> list[str]:
    """Flags in the plan that the code still reads: on HEAD, and on the cleanup branch if it exists."""
    names = [a["flag"] for a in plan["actions"]]
    refs = core.code_refs([root], names)["refs"]
    left = [n for n in names if refs.get(n)]
    if not left:
        return []
    branch = f"flag-hygiene/{plan['id']}"
    has_branch = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "-q", branch],
                                capture_output=True).returncode == 0
    if not has_branch:
        return left
    still = []
    for n in left:
        p = subprocess.run(["git", "-C", root, "grep", "-l", "-w", "-F", n, branch, "--", ".",
                            ":!*.md", ":!.flag-hygiene", ":!flagsmith.json"], capture_output=True, text=True)
        if p.stdout.strip():
            still.append(n)
    return still


def live_check(plan: dict) -> list[str]:
    """Compare Flagsmith now with the plan's snapshot. Returns differences."""
    ctx = plan["project"]
    inv = core.flagsmith_inventory(ctx)
    diffs = []
    for a in plan["actions"]:
        f = inv["features"].get(a["flag"])
        if f is None:
            diffs.append(f"{a['flag']}: no longer exists or already archived")
            continue
        if a.get("conclude"):
            d = core.decide_winner(f.get("experiment"))
            if not f.get("experiment"):
                diffs.append(f"{a['flag']}: the experiment is no longer running")
            elif d["winner"] != a["conclude"]["winner"]:
                diffs.append(f"{a['flag']}: result changed ({d['why']})")
        for env, st in a["before"].items():
            now = f["envs"].get(env)
            if not now or core.state_key(now) != core.state_key(st):
                diffs.append(f"{a['flag']} in {env}: plan saw {core.show_state(st)}, now {core.show_state(now)}")
            elif (now["so"] or now["io"]) and not a.get("conclude"):
                diffs.append(f"{a['flag']} in {env}: overrides were added")
    return diffs


def eval_gate(plan: dict, after: bool = False) -> list[str]:
    """`flagsmith eval <flag> --test` (as a fresh, transient identity) must agree with the plan in every
    environment: on/off before the writes, on/off and the served value after them."""
    bad = []
    for a in plan["actions"]:
        for e in plan["envs"]:
            want = a["serve"]["enabled"] if after else a["before"][e["name"]]["enabled"]
            rc, out = cli.run(["eval", a["flag"], "-e", e["key"], "--identity", "fh-eval-gate", "--test"],
                              jq=".value", check=False)
            if (rc == 0) != bool(want):
                bad.append(f"{a['flag']} in {e['name']}: SDK serves {'on' if rc == 0 else 'off'}, "
                           f"expected {'on' if want else 'off'}")
            elif after and rc == 0 and a.get("conclude"):
                try:
                    got = json.loads(out.strip() or "null")
                except ValueError:
                    got = out.strip()
                if str(got) != str(a["serve"]["value"]):
                    bad.append(f"{a['flag']} in {e['name']}: SDK serves {got!r}, expected {a['serve']['value']!r}")
    return bad


def apply(root: str, pid: str, dry_run: bool = False) -> int:
    plan, path = load(root, pid)
    cmds = commands(plan)
    if dry_run:
        print(f"DRY-RUN plan {pid}: {len(cmds)} Flagsmith write(s), none sent")
        for c in cmds:
            print("  flagsmith " + " ".join(c))
        return 0
    if not cmds:
        print("Nothing to apply.")
        return 0
    rec = check_approval(root, pid, path)
    left = code_clean(root, plan)
    if left:
        raise Refused(f"REFUSED code still reads {', '.join(left)}. Run `fh code {pid}` (and merge) first.")
    diffs = live_check(plan)
    if diffs:
        raise Refused("REFUSED Flagsmith changed since the plan was made:\n  " + "\n  ".join(diffs) +
                      "\nRe-run `fh scan` and `fh plan`.")
    bad = eval_gate(plan)
    if bad:
        raise Refused("REFUSED eval gate: " + "; ".join(bad))
    d = ws(root)
    rb = {"plan_id": pid, "project": plan["project"], "envs": plan["envs"],
          "restore": [{"flag": a["flag"], "archived": True, "before": a["before"], "weights": a.get("weights")}
                      for a in plan["actions"]],
          "approved_by": rec["by"], "approved_at": rec["at"]}
    rbp = os.path.join(d, f"rollback-{pid}.json")
    with open(rbp, "w") as fh:
        json.dump(rb, fh, indent=1)
    with open(os.path.join(d, f"rollback-{pid}.sh"), "w") as fh:
        fh.write("#!/bin/sh\n# Restores every flag plan %s touched: unarchive + per-environment state.\nset -e\n" % pid)
        for c in rollback_commands(rb):
            fh.write("flagsmith " + " ".join(_shq(x) for x in c) + "\n")
    os.chmod(os.path.join(d, f"rollback-{pid}.sh"), 0o755)
    log = open(os.path.join(d, f"apply-{pid}.log"), "a")
    done = 0
    for c in cmds:
        try:
            cli.run(c, allow_write=True)
        except cli.CliError as e:
            log.write(f"FAIL {' '.join(c)} :: {e}\n")
            log.close()
            print(f"STOPPED after {done}/{len(cmds)} writes: {e}\nUndo what ran: fh rollback {pid}")
            return 6
        done += 1
        log.write(f"OK {' '.join(c)}\n")
    log.close()
    archived = verify_archived(plan)
    bad = eval_gate(plan, after=True)
    print(f"APPLIED {pid}: {done} write(s). Archived {archived}/{len(plan['actions'])}. "
          f"Eval gate after: {'ok' if not bad else '; '.join(bad)}. Rollback: fh rollback {pid}")
    return 0 if archived == len(plan["actions"]) and not bad else 7


def verify_archived(plan: dict) -> int:
    pid = plan["project"]["project_id"]
    rows = cli.api_all(f"api/v1/projects/{pid}/features/", "[.[]|select(.is_archived)|.name]")
    names = set(rows)
    return sum(1 for a in plan["actions"] if a["flag"] in names)


def _shq(s: str) -> str:
    return s if re.fullmatch(r"[\w@%+=:,./-]+", s) else "'" + s.replace("'", "'\\''") + "'"


def rollback_commands(rb: dict) -> list[list[str]]:
    pid = str(rb["project"]["project_id"])
    key = {e["name"]: e["key"] for e in rb["envs"]}
    out = []
    for r in rb["restore"]:
        out.append(["feature", "update", r["flag"], "--project", pid, "--unarchive"])
        for env, st in r["before"].items():
            c = ["flag", "update", r["flag"], "--project", pid, "-e", key[env],
                 "--enable" if st["enabled"] else "--disable"]
            if st.get("value") is not None:
                c += ["--value", str(st["value"]).lower() if isinstance(st["value"], bool) else str(st["value"]),
                      "--type", _vtype(st["value"])]
            c += _weights_arg((r.get("weights") or {}).get(env) or {})
            out.append(c + ["--yes"])
    return out


def rollback(root: str, pid: str) -> int:
    """Restore exactly the snapshot taken before apply. Needs no new approval: it can only
    return flags to the state a person already saw and approved."""
    if not re.fullmatch(r"[0-9a-f]{12}", pid or ""):
        raise SystemExit("bad plan id")
    p = os.path.join(ws(root), f"rollback-{pid}.json")
    try:
        with open(p) as fh:
            rb = json.load(fh)
    except (OSError, ValueError):
        raise SystemExit(f"no rollback file for {pid}")
    n = 0
    for c in rollback_commands(rb):
        cli.run(c, allow_write=True)
        n += 1
    inv = core.flagsmith_inventory(rb["project"])
    bad = []
    for r in rb["restore"]:
        f = inv["features"].get(r["flag"])
        if not f:
            bad.append(f"{r['flag']} still archived")
            continue
        for env, st in r["before"].items():
            if core.state_key(f["envs"][env]) != core.state_key(st):
                bad.append(f"{r['flag']} in {env}")
    print(f"ROLLED BACK {pid}: {n} write(s). " + ("All flags match the pre-apply snapshot." if not bad
                                                 else "MISMATCH: " + ", ".join(bad)))
    if any(r.get("weights") for r in rb["restore"]):
        print("Note: a completed experiment stays completed in Flagsmith; its flag values and weights are restored.")
    return 0 if not bad else 8
