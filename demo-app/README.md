# acme-shop (demo fixture)

A tiny shop used to demo `flagsmith-flag-hygiene`. Its flags live in `flagsmith-seed.json`:
three stale flags with code behind them, two orphaned flags, one stalled rollout, one active
rollout, one kill switch, and one flag the code reads that Flagsmith doesn't have.

    npm test    # node --test, no dependencies
