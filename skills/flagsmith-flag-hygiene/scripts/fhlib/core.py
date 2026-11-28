"""Inventory: what Flagsmith serves, what the code reads, and the verdict per flag.

Verdicts (first rule that matches wins; any missing data means KEEP):
  KEEP     permanent tag, multivariate / segment / identity targeting, changed
           recently, or a dynamic key in code might read it
  ORPHAN   no code reads it in the scanned repos           -> archive
  STALE    same state in every environment, idle >= N     -> remove code, archive
  DRIFT    idle >= N but environments disagree (a rollout  -> a human picks the
           that stalled halfway)                              winning environment
  MISSING  code reads a flag Flagsmith doesn't have         -> report only
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from . import cli
from .codemod import BOOL_CALLS, VALUE_CALLS

EXPERIMENT_CALLS = ("getExperimentFlag", "get_experiment_flag")
WIN_AT = 0.95       # a variant must have >= 95% chance to win ...
MIN_USERS = 100     # ... with >= 100 identities in every arm

ENV_ROW = '[.[]|{n:.name,k:.api_key,id:.id,cr:(.minimum_change_request_approvals // null)}]'
FLAG_ROW = '[.[]|{f:.feature,e:.enabled,v:.value,so:.segment_overrides,io:.identity_overrides}]'
STATE_ROW = '[.[]|select(.identity==null and .feature_segment==null)|{f:.feature,u:.updated_at}]'
FEAT_ROW = '[.[]|{id,n:.name,t:.tags,mv:(.multivariate_options|length),c:.created_date}]'
TAG_ROW = '[.[]|select(.is_permanent)|.id]'
XP_ROW = ('[.[]|{id,s:.status,f:.feature.name,o:[(.feature.multivariate_options // [])[]|'
          '{id,k:.key,v:(.string_value // .integer_value // .boolean_value)}]}]')
RES_JQ = ('(.results // {}) as $r | {a:$r.as_of, srm:($r.payload.srm_p_value // null), '
          'm:(($r.payload.metrics // [])[0] // null | if . == null then null else '
          '{inf:(.inference|map_values(.chance_to_win)), lift:(.inference|map_values(.lift)), '
          'n:(.variants|map_values(.n))} end)}')
EXCLUDE = (".flag-hygiene/", "node_modules/", ".git/", "dist/", "build/", "vendor/")
DOC_EXT = (".md", ".mdx", ".rst", ".txt", ".lock", ".svg")  # prose and lockfiles are not code


def parse_age(s: str) -> dt.timedelta:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([dhm])", str(s).strip())
    if not m:
        raise SystemExit(f"bad --stale-after {s!r}: use e.g. 30d, 12h or 45m")
    n, u = float(m.group(1)), m.group(2)
    return dt.timedelta(days=n) if u == "d" else dt.timedelta(hours=n) if u == "h" else dt.timedelta(minutes=n)


def fmt_age(td: dt.timedelta) -> str:
    s = td.total_seconds()
    if s >= 86400:
        return f"{int(s // 86400)}d"
    if s >= 3600:
        return f"{int(s // 3600)}h"
    return f"{int(s // 60)}m"


def _ts(s: str | None):
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def context() -> dict:
    c = cli.json_of(["config"], "{p:.project.value,u:.apiUrl.value}")
    if not c or not c.get("p"):
        raise SystemExit("No Flagsmith project bound. Run `flagsmith init` here, or set FLAGSMITH_PROJECT.")
    p = cli.json_of(["project", "get", str(c["p"])], "{id,name,d:(.stale_flags_limit_days // 30)}")
    return {"project_id": p["id"], "project": p["name"], "api_url": c.get("u") or "https://api.flagsmith.com",
            "project_stale_days": p.get("d") or 30}


def flagsmith_inventory(ctx: dict) -> dict:
    pid = ctx["project_id"]
    envs = cli.json_of(["environment", "list", "--project", str(pid)], ENV_ROW)
    if not envs:
        raise SystemExit("The project has no environments.")
    envs.sort(key=lambda e: bool(re.search(r"prod|live", e["n"], re.I)))  # Production last

    def per_env(e):
        flags = cli.json_of(["flag", "list", "--project", str(pid), "-e", e["k"]], FLAG_ROW)
        states = cli.api_all(f"api/v1/environments/{e['k']}/featurestates/", STATE_ROW)
        try:
            xps = cli.api_all(f"api/v1/environments/{e['k']}/experiments/", XP_ROW)
        except cli.CliError:
            xps = []  # no Experimentation on this instance
        return e["n"], flags, states, xps

    with ThreadPoolExecutor(max_workers=6) as ex:
        fut_feats = ex.submit(cli.api_all, f"api/v1/projects/{pid}/features/?is_archived=false", FEAT_ROW)
        fut_tags = ex.submit(cli.api_all, f"api/v1/projects/{pid}/tags/", TAG_ROW)
        per = list(ex.map(per_env, envs))
        feats, perm_tags = fut_feats.result(), set(fut_tags.result())
    by_name = {f["n"]: {"id": f["id"], "name": f["n"], "permanent": bool(set(f.get("t") or []) & perm_tags),
                        "mv": f.get("mv") or 0, "created": f.get("c"), "envs": {}} for f in feats}
    id_to_name = {f["id"]: f["n"] for f in feats}
    env_key = {e["n"]: e["k"] for e in envs}
    running = []
    for env_name, flags, states, xps in per:
        for x in xps:
            if x.get("s") == "running" and x.get("f") in by_name:
                running.append((env_name, x))
        upd = {id_to_name.get(s["f"]): s["u"] for s in states}
        for r in flags:
            f = by_name.get(r["f"])
            if f is None:
                continue
            f["envs"][env_name] = {"enabled": bool(r["e"]), "value": r.get("v"), "so": r.get("so") or 0,
                                   "io": r.get("io") or 0, "updated": upd.get(r["f"])}

    def results(item):
        env_name, x = item
        res = cli.json_of(["api", f"api/v1/environments/{env_key[env_name]}/experiments/{x['id']}/results/"], RES_JQ)
        return env_name, x, res

    with ThreadPoolExecutor(max_workers=4) as ex:
        for env_name, x, res in ex.map(results, running):
            by_name[x["f"]]["experiment"] = {"env": env_name, "env_key": env_key[env_name], "id": x["id"],
                                            "options": x.get("o") or [], "result": res}
    return {"envs": envs, "features": by_name}


def decide_winner(exp: dict, win_at: float = WIN_AT, min_users: int = MIN_USERS) -> dict:
    """Read Flagsmith's Bayesian result. Never guesses: anything short of the rule is 'no decision'."""
    res = (exp or {}).get("result") or {}
    m = res.get("m")
    if not m or not m.get("n"):
        return {"winner": None, "why": "no results yet"}
    n = m["n"]
    users = ", ".join(f"{k} {n[k]}" for k in sorted(n, key=lambda k: k != "control"))
    if res.get("srm") is not None and res["srm"] < 0.01:
        return {"winner": None, "why": f"sample ratio mismatch (p={res['srm']:.3g}): fix the split first"}
    if min(n.values()) < min_users:
        return {"winner": None, "why": f"not enough users yet ({users}; need {min_users} per arm)"}
    inf, lift = m.get("inf") or {}, m.get("lift") or {}
    best = max(inf, key=inf.get) if inf else None
    keys = {o["k"]: o for o in exp.get("options") or []}
    if best and inf[best] >= win_at and best in keys:
        o = keys[best]
        return {"winner": best, "value": o["v"], "option": o["id"], "chance": inf[best], "lift": lift.get(best),
                "why": f"{best} wins {inf[best]:.1%} ({lift.get(best, 0):+.1%}); users {users}"}
    if len(inf) == 1 and best and inf[best] <= 1 - win_at:
        return {"winner": "control", "value": "control", "option": None, "chance": 1 - inf[best],
                "why": f"control wins {1 - inf[best]:.1%}; users {users}"}
    top = f"best {best} {inf[best]:.1%}" if best else "no inference"
    return {"winner": None, "why": f"no clear winner ({top} < {win_at:.0%}); users {users}"}


# --------------------------------------------------------------------------- code references
def _git_files(root: str) -> list[str]:
    p = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(f"{root} is not a git repository (needed to find code references)")
    return [f for f in p.stdout.splitlines()
            if f and not f.startswith(EXCLUDE) and not f.lower().endswith(DOC_EXT) and f != "flagsmith.json"]


def code_refs(roots: list[str], names: list[str]) -> dict:
    """One pass over each repo: exact-name string references, flag-call names, dynamic keys."""
    refs = {n: [] for n in names}
    called: dict[str, list[str]] = {}
    dynamic: list[tuple[str, str]] = []
    if not names:
        names = []
    name_re = re.compile(r"(?<![\w-])(%s)(?![\w-])" % "|".join(sorted(map(re.escape, names), key=len, reverse=True))) if names else None
    call_re = re.compile(r"\.(?:%s)\(\s*(['\"`])([\w\-.:]+)\1\s*[,)]" % "|".join(BOOL_CALLS + VALUE_CALLS + EXPERIMENT_CALLS))
    dyn_re = re.compile(r"\.(?:%s)\(\s*(?:`([\w\-]*)\$\{|f?['\"]([\w\-]*)\{?['\"]?\s*\+|f['\"]([\w\-]*)\{)" % "|".join(BOOL_CALLS + VALUE_CALLS))
    for root in roots:
        multi = len(roots) > 1
        for rel in _git_files(root):
            path = f"{root.rstrip('/')}/{rel}"
            try:
                with open(path, "rb") as fh:
                    data = fh.read(2_000_001)
            except OSError:
                continue
            if len(data) > 2_000_000 or b"\0" in data[:4096]:
                continue
            text = data.decode("utf-8", "replace")
            shown = f"{root.rstrip('/')}/{rel}" if multi else rel
            for i, line in enumerate(text.splitlines(), 1):
                if name_re:
                    for m in name_re.finditer(line):
                        loc = f"{shown}:{i}"
                        if not refs[m.group(1)] or refs[m.group(1)][-1] != loc:
                            refs[m.group(1)].append(loc)
                for m in call_re.finditer(line):
                    called.setdefault(m.group(2), []).append(f"{shown}:{i}")
                for m in dyn_re.finditer(line):
                    prefix = next((g for g in m.groups() if g is not None), "")
                    dynamic.append((prefix, f"{shown}:{i}"))
    return {"refs": refs, "called": called, "dynamic": dynamic}


# --------------------------------------------------------------------------- classification
def state_key(st: dict):
    return (bool(st["enabled"]), json.dumps(st.get("value"), sort_keys=True))


def classify(inv: dict, code: dict, stale_after: dt.timedelta, now: dt.datetime | None = None,
             expect_differs: set | None = None) -> list[dict]:
    now = now or dt.datetime.now(dt.timezone.utc)
    env_names = [e["n"] for e in inv["envs"]]
    out = []
    for name, f in sorted(inv["features"].items()):
        envs = f["envs"]
        refs = code["refs"].get(name, [])
        times = [t for t in (_ts(s.get("updated")) for s in envs.values()) if t] or [_ts(f.get("created"))]
        last = max([t for t in times if t] or [now])
        idle = now - last
        row = {"flag": name, "id": f["id"], "idle": fmt_age(idle), "idle_s": int(idle.total_seconds()),
               "refs": refs, "envs": {n: {"enabled": envs[n]["enabled"], "value": envs[n]["value"]}
                                      for n in env_names if n in envs}}
        dyn = [loc for p, loc in code["dynamic"] if p and name.startswith(p)] + \
              [loc for p, loc in code["dynamic"] if not p]
        if f.get("experiment"):
            d = decide_winner(f["experiment"])
            row.update(verdict="EXPERIMENT", why=d["why"], experiment=f["experiment"], decision=d)
            if d["winner"]:
                prod = envs.get(env_names[-1]) or {}
                row["serve"] = {"enabled": bool(prod.get("enabled", True)), "value": d["value"]}
        elif len(envs) != len(env_names):
            row.update(verdict="KEEP", why="state missing in some environment")
        elif f["permanent"]:
            row.update(verdict="KEEP", why="permanent tag")
        elif f["mv"] or any(s["so"] or s["io"] for s in envs.values()):
            what = "multivariate" if f["mv"] else "segment/identity overrides"
            row.update(verdict="KEEP", why=f"{what}: targeting still in use")
        elif idle < stale_after:
            row.update(verdict="KEEP", why=f"active: changed {fmt_age(idle)} ago")
        elif not refs and dyn:
            row.update(verdict="KEEP", why=f"no literal reference, but a dynamic key may read it ({dyn[0]})")
        elif not refs:
            row.update(verdict="ORPHAN", why="no code reference", serve=_uniform(envs, env_names))
        elif len({state_key(s) for s in envs.values()}) == 1:
            row.update(verdict="STALE", why="same in every environment", serve=_uniform(envs, env_names))
        elif expect_differs and name in expect_differs:
            row.update(verdict="KEEP", why="allowed to differ (policy)")
        else:
            row.update(verdict="DRIFT", why="environments disagree; rollout stalled")
        out.append(row)
    known = set(inv["features"])
    for name, locs in sorted(code["called"].items()):
        if name not in known:
            out.append({"flag": name, "verdict": "MISSING", "why": "read in code, not in Flagsmith",
                        "refs": locs, "envs": {}, "idle": "-"})
    return out


def _uniform(envs: dict, env_names: list[str]):
    s = envs[env_names[0]] if env_names and env_names[0] in envs else next(iter(envs.values()))
    return {"enabled": bool(s["enabled"]), "value": s.get("value")}


def show_state(st: dict | None) -> str:
    if not st:
        return "-"
    on = "on" if st["enabled"] else "off"
    v = st.get("value")
    if v is None or v == "":
        return on
    return f"{on}={json.dumps(v) if isinstance(v, str) else v}"
