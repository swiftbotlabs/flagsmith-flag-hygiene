#!/usr/bin/env python3
"""Sum the per-turn `usage` of every recorded agent run (bench/runs/**/*.json) into one table.

    python3 bench/summarize.py [bench/runs/v2]

fresh = input + cache-write + output tokens (each counted once); full = fresh + cache reads (every model call
re-reads the cached context). Seconds are wall time of the agent turns.
"""
import glob
import json
import os
import sys


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")
    rows = []
    for p in sorted(glob.glob(os.path.join(root, "**", "*.json"), recursive=True)):
        try:
            rec = json.load(open(p))
        except ValueError:
            continue
        if "turns" not in rec or "total" not in rec:
            continue
        t = rec["total"]
        fresh = t["input_tokens"] + t["cache_creation_input_tokens"] + t["output_tokens"]
        full = fresh + t["cache_read_input_tokens"]
        secs = sum(x.get("seconds", 0) for x in rec["turns"])
        rows.append((os.path.relpath(p, root), rec.get("skill"), len(rec["turns"]), fresh, full, round(secs)))
    print(f"{'run':40} {'skill':5} {'turns':>5} {'fresh':>8} {'full':>10} {'secs':>5}")
    for r in rows:
        print(f"{r[0]:40} {str(r[1]):5} {r[2]:>5} {r[3]:>8,} {r[4]:>10,} {r[5]:>5}")


if __name__ == "__main__":
    main()
