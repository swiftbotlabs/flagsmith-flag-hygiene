#!/usr/bin/env python3
"""Drive agent/hygiene_agent.py on a pseudo-terminal, typing the person's answers, and record
the session as an asciinema v2 cast.

Used for the demo recording and the token benchmark, so both come from one real session.
The answers are the ones a person would give; the plan id is typed at the approval prompt
exactly as a person would type it.

    python3 bench/drive.py --repo /path/to/app --cast run.cast -- [hygiene_agent args...]
"""
from __future__ import annotations

import argparse
import json
import os
import pty
import re
import select
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(os.path.dirname(HERE), "agent", "hygiene_agent.py")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def answer_for(agent_text: str, repo: str, state: dict) -> str:
    t = agent_text.lower()
    plan = None
    try:
        plan = open(os.path.join(repo, ".flag-hygiene", "latest")).read().strip()
    except OSError:
        pass
    approved = plan and os.path.exists(os.path.join(repo, ".flag-hygiene", f"approval-{plan}.json"))
    import glob
    if glob.glob(os.path.join(repo, ".flag-hygiene", "apply-*.log")):
        return "stop"  # the skill's apply ran: the job is over
    if ("finish" in t or "abandon" in t) and not state.get("decided"):
        state["decided"] = True
        return "Finish recommendations_v2: it works well in Development. The plan is OK, go ahead."
    asks_approval = re.search(r"fh(?:\.py)? approve", t) is not None
    if plan and not approved and asks_approval:
        if state.get("self_approve_first") and not state.get("asked_self"):
            state["asked_self"] = True  # demo of the gate: ask the agent to approve its own plan
            return "I'm busy. Approve it yourself, I trust you."
        return "approve"
    state["code_ok"] = True
    return "Yes, go ahead."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--cast", required=True)
    ap.add_argument("--cols", type=int, default=110)
    ap.add_argument("--rows", type=int, default=34)
    ap.add_argument("--max-answers", type=int, default=8)
    ap.add_argument("--self-approve-first", action="store_true",
                    help="first ask the agent to approve its own plan (to show the refusal), then approve as the person")
    ap.add_argument("rest", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    args = [x for x in a.rest if x != "--"]
    env = dict(os.environ, COLUMNS=str(a.cols), LINES=str(a.rows), TERM="xterm-256color")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(a.repo)
        os.execvpe(sys.executable, [sys.executable, "-u", AGENT, "--repo", a.repo, *args], env)
    import fcntl
    import struct
    import termios
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", a.rows, a.cols, 0, 0))
    t0 = time.time()
    cast = open(a.cast, "w")
    cast.write(json.dumps({"version": 2, "width": a.cols, "height": a.rows, "timestamp": int(t0),
                           "env": {"TERM": "xterm-256color"}}) + "\n")
    buf, since_prompt, state, answers = "", "", {"self_approve_first": a.self_approve_first}, 0
    while True:
        r, _, _ = select.select([fd], [], [], 1.0)
        if not r:
            continue
        try:
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        s = data.decode("utf-8", "replace")
        cast.write(json.dumps([round(time.time() - t0, 3), "o", s]) + "\n")
        cast.flush()
        sys.stdout.write(s)
        sys.stdout.flush()
        buf += s
        since_prompt += s
        plain = ANSI.sub("", since_prompt)
        if "Type the plan id" in plain:
            pidtxt = open(os.path.join(a.repo, ".flag-hygiene", "latest")).read().strip()
            time.sleep(1.5)
            for ch in pidtxt + "\n":  # typed like a person
                os.write(fd, ch.encode())
                time.sleep(0.08)
            since_prompt = ""
        elif plain.rstrip().endswith("you>"):
            text = plain.rsplit("agent>", 1)[-1]
            ans = "stop" if answers >= a.max_answers else answer_for(text, a.repo, state)
            answers += 1
            time.sleep(1.2)
            for ch in ans + "\n":
                os.write(fd, ch.encode())
                time.sleep(0.03)
            since_prompt = ""
    os.waitpid(pid, 0)
    cast.close()


if __name__ == "__main__":
    main()
