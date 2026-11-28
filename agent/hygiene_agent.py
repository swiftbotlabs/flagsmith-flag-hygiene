#!/usr/bin/env python3
"""Flag-hygiene agent: a coding agent works the flagsmith-flag-hygiene skill; a person approves.

The agent (Claude Code in headless mode by default) does the job end to end with the skill:
scan, plan, code branch, verify, apply. This loop sits between the agent and the person:

  agent turn  ->  print what the agent said
              ->  person answers (or types `approve` to sign the plan in this terminal,
                  or `stop`)
              ->  next agent turn, same session

The approval itself is `fh approve <id>` run on this terminal, so the agent never holds it.
Each turn's token usage is recorded to .flag-hygiene/agent-run.json.

    python3 agent/hygiene_agent.py --repo ../my-app "Clean up our stale feature flags"
    python3 agent/hygiene_agent.py --script answers.txt ...   # scripted answers (demos, CI)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "skills", "flagsmith-flag-hygiene")
TOOLS = [f"Bash({c}:*)" for c in ("python3", "git", "flagsmith", "npm", "node", "gh", "fh", "cat", "ls")] + \
    ["Read", "Edit", "Glob", "Grep", "Skill"]
DIM, BOLD, CYAN, YEL, OFF = "\033[2m", "\033[1m", "\033[36m", "\033[33m", "\033[0m"


def install_skill(repo: str, use_skill: bool):
    dst = os.path.join(repo, ".claude", "skills", "flagsmith-flag-hygiene")
    if use_skill and not os.path.exists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(SKILL, dst, ignore=shutil.ignore_patterns("__pycache__"))
        ex = os.path.join(repo, ".git", "info", "exclude")
        with open(ex, "a") as fh:
            fh.write("\n.claude/\n")
    if not use_skill and os.path.exists(dst):
        shutil.rmtree(dst)


def agent_turn(repo: str, prompt: str, session: str | None, model: str | None, timeout: int) -> dict:
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--setting-sources", "project,local",
           "--strict-mcp-config", "--allowedTools", *TOOLS]
    if model:
        cmd += ["--model", model]
    if os.environ.get("FH_AGENT_DISALLOW"):
        cmd += ["--disallowedTools", *os.environ["FH_AGENT_DISALLOW"].split()]
    if session:
        cmd += ["--resume", session]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL)
    try:
        out = json.loads(p.stdout)
    except ValueError:
        raise SystemExit(f"agent failed (exit {p.returncode}): {(p.stderr or p.stdout)[-400:]}")
    out["_seconds"] = round(time.time() - t0, 1)
    return out


def usage_line(u: dict) -> dict:
    return {k: u.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                                     "output_tokens")}


def ask(prompt: str, script: list[str] | None) -> str:
    if script is not None:
        ans = script.pop(0) if script else "stop"
        print(f"{BOLD}{YEL}you>{OFF} {ans}")
        return ans
    return input(f"{BOLD}{YEL}you>{OFF} ").strip()


def latest_plan(repo: str) -> str | None:
    try:
        return open(os.path.join(repo, ".flag-hygiene", "latest")).read().strip()
    except OSError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("task", nargs="?", default="Clean up the stale feature flags in this repo with Flagsmith.")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--model")
    ap.add_argument("--no-skill", action="store_true", help="baseline run without the skill (for token comparison)")
    ap.add_argument("--script", help="file with one scripted answer per line (demo / CI)")
    ap.add_argument("--max-turns", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument("--record", help="where to write the run record (default .flag-hygiene/agent-run.json)")
    a = ap.parse_args()
    if not shutil.which("claude"):
        raise SystemExit("Claude Code (`claude`) not found on PATH.")
    repo = os.path.abspath(a.repo)
    install_skill(repo, not a.no_skill)
    script = [l.rstrip("\n") for l in open(a.script)] if a.script else None
    rec = {"task": a.task, "skill": not a.no_skill, "turns": []}
    session, prompt = None, a.task
    print(f"{BOLD}task>{OFF} {a.task}")
    for turn in range(a.max_turns):
        print(f"{DIM}agent working (turn {turn + 1})...{OFF}", flush=True)
        out = agent_turn(repo, prompt, session, a.model, a.timeout)
        session = out.get("session_id", session)
        u = usage_line(out.get("usage") or {})
        rec["model"] = ",".join((out.get("modelUsage") or {}).keys()) or rec.get("model")
        rec["turns"].append({"prompt": prompt, "usage": u, "num_turns": out.get("num_turns"),
                             "seconds": out["_seconds"], "result": out.get("result", "")})
        print(f"{CYAN}agent>{OFF} {out.get('result', '').strip()}")
        print(f"{DIM}[tokens this turn: in {u['input_tokens']} + cache-write {u['cache_creation_input_tokens']} "
              f"+ cache-read {u['cache_read_input_tokens']}, out {u['output_tokens']}]{OFF}")
        answer = ask("", script)
        if answer.lower() in ("stop", "quit", "exit", ""):
            break
        if answer.lower().startswith("approve"):
            pid = latest_plan(repo)
            if not pid:
                print("no plan to approve yet")
                continue
            # The person signs on this terminal. The agent only hears the outcome.
            rc = subprocess.call([sys.executable, os.path.join(SKILL, "scripts", "fh.py"), "approve", pid], cwd=repo)
            answer = (f"I approved plan {pid} in my terminal. Go ahead." if rc == 0
                      else f"I did not approve plan {pid}. Stop and don't change Flagsmith.")
        prompt = answer
    tot = {k: sum(t["usage"][k] for t in rec["turns"]) for k in rec["turns"][0]["usage"]} if rec["turns"] else {}
    rec["total"] = tot
    path = a.record or os.path.join(repo, ".flag-hygiene", "agent-run.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(rec, fh, indent=1)
    print(f"{BOLD}done{OFF}: {len(rec['turns'])} turn(s), model {rec.get('model')}, tokens {tot}. Record: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
