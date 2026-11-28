#!/usr/bin/env python3
"""Measure the skill's token footprint and compare recorded agent runs.

  python3 bench/measure_tokens.py [--scan-output FILE] [--run with.json] [--run without.json]

Static sizes use tiktoken's cl100k_base when installed (a close proxy for Claude's tokenizer;
it is not the same tokenizer), else characters / 4. Agent runs are read from the run records
that agent/hygiene_agent.py writes: those numbers are the usage the model API itself reported.
"""
from __future__ import annotations

import argparse
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "flagsmith-flag-hygiene")

try:
    import tiktoken
    _enc = tiktoken.get_encoding("cl100k_base")
    METHOD = "tiktoken cl100k_base"

    def count(s: str) -> int:
        return len(_enc.encode(s))
except ImportError:  # pragma: no cover
    METHOD = "chars/4 estimate"

    def count(s: str) -> int:
        return (len(s) + 3) // 4


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan-output", action="append", default=[])
    ap.add_argument("--run", action="append", default=[])
    a = ap.parse_args()
    text = open(os.path.join(SKILL, "SKILL.md")).read()
    fm = re.match(r"---\n(.*?)\n---\n", text, re.S).group(1)
    print(f"method: {METHOD}")
    print(f"metadata (name+description, always loaded): {count(fm)}")
    print(f"SKILL.md (loaded on activation): {count(text)}")
    for f in sorted(os.listdir(os.path.join(SKILL, "references"))):
        print(f"references/{f} (on demand): {count(open(os.path.join(SKILL, 'references', f)).read())}")
    for f in a.scan_output:
        print(f"{os.path.basename(f)}: {count(open(f).read())}")
    for r in a.run:
        rec = json.load(open(r))
        t = rec["total"]
        allin = sum(t.values())
        print(f"run {os.path.basename(r)} skill={rec['skill']} model={rec.get('model')} turns={len(rec['turns'])}: "
              f"input {t['input_tokens']}, cache-write {t['cache_creation_input_tokens']}, "
              f"cache-read {t['cache_read_input_tokens']}, output {t['output_tokens']}, all {allin}")


if __name__ == "__main__":
    main()
