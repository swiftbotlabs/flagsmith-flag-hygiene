#!/usr/bin/env python3
"""Simulated shoppers for the demo A/B tests, through the official Flagsmith Python SDK (6.3+).

Each simulated user is an identity: `get_experiment_flag` serves the variation and records the
exposure; `track_event` records the conversion with a set probability per variation. The hackathon
allows simulated traffic; the rates below are the simulation's ground truth, so the result can be
checked against them.

    FLAGSMITH_SERVER_KEY=<server-side key> python3 tests/simulate_traffic.py --flag checkout_cta \
        --event checkout_click --rate control=0.10 --rate buy_now=0.16 --users 1000 --prefix shopper-a
"""
import argparse
import os
import random
import sys

from flagsmith import Flagsmith
from flagsmith.analytics import EventProcessorConfig


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flag", required=True)
    ap.add_argument("--event", required=True)
    ap.add_argument("--rate", action="append", required=True, help="value=probability")
    ap.add_argument("--users", type=int, default=1000)
    ap.add_argument("--prefix", default="shopper")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    key = os.environ.get("FLAGSMITH_SERVER_KEY")
    if not key:
        sys.exit("set FLAGSMITH_SERVER_KEY (a server-side environment key)")
    rates = {k: float(v) for k, v in (r.split("=", 1) for r in a.rate)}
    rnd = random.Random(a.seed)
    fs = Flagsmith(environment_key=key, enable_local_evaluation=True, enable_events=True,
                   event_processor_config=EventProcessorConfig(max_buffer_items=1000))
    seen, conv = {}, {}
    try:
        for i in range(a.users):
            ident = f"{a.prefix}-{i:05d}"
            flag = fs.get_experiment_flag(a.flag, identifier=ident)
            v = str(flag.value)
            seen[v] = seen.get(v, 0) + 1
            if rnd.random() < rates.get(v, 0.0):
                fs.track_event(a.event, identifier=ident)
                conv[v] = conv.get(v, 0) + 1
            if i % 50 == 49:
                fs.flush_events()  # the buffer drops its oldest events when full
        fs.flush_events()
    finally:
        fs.close()
    for v in sorted(seen):
        print(f"{a.flag} {v}: users {seen[v]}, conversions {conv.get(v, 0)}")


if __name__ == "__main__":
    main()
