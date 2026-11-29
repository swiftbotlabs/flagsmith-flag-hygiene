# flagsmith-flag-hygiene

**An Agent Skill that pays off feature-flag debt in Flagsmith, end to end, and never touches production without a person's sign-off.**

It finds the flags you can retire, removes their dead code on a branch, and archives them with the Flagsmith CLI after you approve, with a rollback ready.

[![Watch the 2-minute demo: a real Claude Code run on Flagsmith Cloud](docs/img/video-poster-v3.png)](https://youtu.be/q6J76xjwCLw)

**[Watch the demo (2 min)](https://youtu.be/q6J76xjwCLw)**: a real Claude Code run on Flagsmith Cloud. 6 dead flags retired, 8 files cleaned, 1 approval typed by a person, under 2 minutes of agent time.

- **Finds** stale flags (same state everywhere, unchanged for N days), orphaned flags (no code reads them), stalled rollouts (environments disagree and nobody touched it), and flags your code reads that Flagsmith doesn't have.
- **Closes A/B tests.** Reads Flagsmith Experimentation's result and ships a variant only when it clearly won (>= 95% chance to win, >= 100 users per arm). No clear winner: the test keeps running. It never picks one.
- **Removes the dead code** with a deterministic codemod for JS/TS, Python and CI gates, then runs your tests.
- **Stops and asks.** Flagsmith writes need `fh approve <id>`, typed by a person in a terminal. The agent can't do it.
- **Undoable.** A rollback file restores every flag and environment value it changed.

Built on the free Flagsmith CLI, so it works on the free plan (tested on Flagsmith Cloud) and against self-hosted instances. Flagsmith's built-in stale-flag tagging needs the Scale-up plan.

**Three commands:**

```sh
git clone https://github.com/swiftbotlabs/flagsmith-flag-hygiene && cp -r flagsmith-flag-hygiene/skills/flagsmith-flag-hygiene .claude/skills/
flagsmith login && flagsmith init
claude "Clean up the stale feature flags in this repo"
```

**Tokens:** about 17k fresh context per job (16,914 mean over 5 real runs; 260,054 full session incl. cached re-reads), against 56,294 and 1,363,342 without the skill. Every run is in [TOKENS.md](TOKENS.md).

---

## Install

You need the [Flagsmith CLI](https://docs.flagsmith.com/integrating-with-flagsmith/CLI) v2+, `git` and Python 3.9+ (stdlib only).

```sh
brew install Flagsmith/tap/flagsmith        # or: npm i -g @flagsmith/cli
flagsmith login && flagsmith init           # or set FLAGSMITH_API_KEY + FLAGSMITH_PROJECT
```

Add the skill to your agent:

```sh
git clone https://github.com/swiftbotlabs/flagsmith-flag-hygiene
# Claude Code (this project only, or ~/.claude/skills for all projects)
cp -r flagsmith-flag-hygiene/skills/flagsmith-flag-hygiene .claude/skills/
# Any Agent Skills client (Codex, Cursor, Gemini CLI, ...): copy the same folder
# into that client's skills directory.
```

## Quickstart

Ask your agent: *"Clean up the stale feature flags in this repo."* It loads the skill and runs:

```text
fh scan                     → what can go, and why
fh plan                     → dry-run plan (plan-<id>.json + plan-<id>.md), then it stops and asks you
fh code <id>                → branch flag-hygiene/<id>, dead code removed, tests run, committed
fh approve <id>             → YOU, in your terminal: type the plan id
fh apply <id>               → re-checks, eval gate, rollback file, then archive in Flagsmith
fh rollback <id>            → if you change your mind
```

`fh` is `python3 skills/flagsmith-flag-hygiene/scripts/fh.py` (or put `scripts/` on your PATH).

## A real run

![The real run, condensed](docs/img/hero.png)

An earlier run (v1.0, before A/B support): Claude Code (Claude Opus 5.5) with this skill, on a Flagsmith Cloud project (free plan, two environments) and the [demo shop](demo-app/). The demo flags were created minutes earlier, so the repo's policy file (`.flag-hygiene.json`) sets the threshold to 10 minutes. The agent ran the scan, asked which way to settle `recommendations_v2`, planned, rewrote 8 files (and deleted the two helpers left unused), and applied after the approval:

```text
$ fh scan
toggle-wars-demo · 2 envs (Development,Production) · 8 flags · stale after 10m
STALE   free_shipping_threshold  on=50      idle 11m   refs 4
STALE   legacy_search            off        idle 11m   refs 4
STALE   new_checkout             on         idle 11m   refs 5
ORPHAN  old_onboarding           off        idle 10m   refs 0
ORPHAN  promo_banner_2025        on="Holiday sale" idle 11m   refs 0
DRIFT   recommendations_v2       Dev=on Pro=off  idle 10m refs 2
MISSING gift_cards               read in code, not in Flagsmith: src/home.js:3
KEEP    dark_mode                active: changed 0m ago
KEEP    payments_kill_switch     permanent tag
NEXT fh plan --resolve recommendations_v2=finish|abandon

$ fh approve 08e33af52914          # the person, in their own terminal
Plan 08e33af52914 for project toggle-wars-demo will run these Flagsmith writes:
  flagsmith flag update recommendations_v2 --project 56903 -e <prod> --enable --yes
  flagsmith feature update free_shipping_threshold --project 56903 --archive
  ...  (5 more archives)
Production flag changes: 1. Archives: 6 (project-wide).
Type the plan id to approve, anything else to cancel: 08e33af52914

$ fh apply 08e33af52914
APPLIED 08e33af52914: 7 write(s). Archived 6/6. Eval gate after: ok. Rollback: fh rollback 08e33af52914

$ fh rollback 08e33af52914
ROLLED BACK 08e33af52914: 18 write(s). All flags match the pre-apply snapshot.
```

## A/B tests: ship the winner, retire the loser

The demo shop runs two real A/B tests on Flagsmith Cloud, set up with the CLI the way Flagsmith's coding-agent
guide does it ([tests/seed_experiment.py](tests/seed_experiment.py)): a multivariate flag with a keyed variant, an
occurrence metric, a 50/50 experiment on 100% of identities. Traffic is simulated (allowed by the hackathon):
1,200 shoppers per test through the official Python SDK, `get_experiment_flag` for the exposure and `track_event`
for the conversion ([tests/simulate_traffic.py](tests/simulate_traffic.py)).

| Test | Hypothesis | Simulated truth | Flagsmith's result | Skill |
|---|---|---|---|---|
| `checkout_cta`: "Checkout" vs "Buy now" | "Buy now" gets more shoppers to click through to checkout | 10% vs 16% | `buy_now` 97.8% chance to win, +39.8% (766 / 822 users) | ships `buy_now` (re-runs of this test for the benchmark: 98.2-99.8%) |
| `search_placeholder`: "Search" vs example queries | examples get more searches | 20% vs 20% | `examples` 69.8% (794 / 747) | keeps it running |

![Results of both A/B tests, read from Flagsmith Experimentation](docs/img/ab-results.png)

After the person's approval, `fh apply` completes the experiment with the winner, serves the winning value in every
environment with the variant weight at 0, checks it with `flagsmith eval --identity ... --test`, and archives the
flag. The codemod keeps the winner's branch:

```diff
- return flags.getExperimentFlag('checkout_cta', user.id).value === 'buy_now' ? 'Buy now' : 'Checkout';
+ return 'Buy now';
```

Asking the skill to ship `search_placeholder` anyway (`--resolve search_placeholder=examples`) is refused.
Tests cover the rule both ways: 96% ships, 94% doesn't, too few users or a failed sample-ratio check doesn't.

## How it uses Flagsmith

Every read and write goes through the Flagsmith CLI, with `--json` and a `--jq` projection so the agent only gets the fields it needs:

| Step | CLI |
|---|---|
| Project, threshold | `flagsmith config`, `flagsmith project get <id> --jq '{id,name,d:.stale_flags_limit_days}'` |
| State per environment | `flagsmith flag list -e <env> --jq '[.[]\|{f:.feature,e:.enabled,v:.value,so:.segment_overrides,io:.identity_overrides}]'` |
| Last change per flag | `flagsmith api api/v1/environments/<env>/featurestates/ --jq '...updated_at'` |
| Tags, variants | `flagsmith api api/v1/projects/<id>/features/`, `.../tags/` (permanent tags are never touched) |
| Eval gate | `flagsmith eval <flag> -e <env> --test` before and after every write |
| Finish a stalled rollout | `flagsmith flag update <flag> -e <env> --enable --yes` (only in `apply`) |
| Archive / undo | `flagsmith feature update <flag> --archive` / `--unarchive` |
| CI gates in your code | `flagsmith eval new_checkout --test && ./deploy.sh` becomes `./deploy.sh` |

A scan is 2 + 2 calls per environment, in parallel, and prints one line per flag.

## Safety model

| Step | Writes to Flagsmith? | Gate |
|---|---|---|
| `scan`, `plan` | No | Read-only. The plan id is the sha256 of the plan. |
| `code`, `verify` | No | Local branch; refuses on a dirty tree; tests must pass. |
| `approve` | No | Needs an interactive terminal. A person types the plan id. |
| `apply` | Yes | Refuses unless: plan unedited, approved < 24 h ago, code no longer reads the flags, Flagsmith unchanged since the plan, `eval --test` agrees in every environment. Rollback written first. |
| `rollback` | Yes | Can only restore the pre-apply snapshot. |

Kept, always: flags with a permanent tag, multivariate variants, segment or identity overrides, a recent change, or a possible dynamic key in code (`` isFeatureEnabled(`promo_${x}`) ``). Missing data means keep. Nothing is ever deleted. Full details: [references/safety.md](skills/flagsmith-flag-hygiene/references/safety.md).

## Token efficiency

The scripts do the fetching, joining and code edits, so the model reads a few lines, not API JSON.
Real Claude Code runs (Claude Opus 5.5) on the same job, with and without the skill. Every run is listed in
[TOKENS.md](TOKENS.md), bad ones included.

| | With the skill (n = 5) | Without (n = 2) |
|---|---|---|
| Full session incl. cached re-reads, mean | **260,054** | 1,363,342 |
| Full session, the two clean runs | **215,287 / 216,602** | |
| Fresh context + output, mean | **16,914** | 56,294 |
| Turns | 3-4 | 5 |
| Job done | whole job in 4 of 5 runs | partly, in both |

The skill itself: description 200 tokens, SKILL.md 757.

## How it compares

Closest public cleanup skills, from their own SKILL.md files (read 2026-11-28): PostHog's
[`cleaning-up-stale-feature-flags`](https://github.com/PostHog/skills/tree/HEAD/skills/omnibus/cleaning-up-stale-feature-flags)
and Unleash's [`featureops` skill](https://github.com/Unleash/unleash-claude-skills/tree/HEAD/skills/featureops); and two other
Toggle Wars entries that touch the same job, from their READMEs (read 2026-11-30):
[FlagPilot](https://github.com/gaikwadashutosh35/flagpilot-ai) (Track 1: an experiment copilot) and
[guildgate](https://github.com/afreenorbit/guildgate-flagsmith) (a Discord release agent whose Track 4 skill archives stale flags).
Each is good at what it sets out to do; the table only covers the cleanup and close-out job.

| | flag-hygiene | guildgate skill | FlagPilot | PostHog skill | Unleash skill |
|---|---|---|---|---|---|
| Finds stale and unused flags | yes (any plan, from CLI data; also flags no code reads) | yes (deterministic: unchanged, no overrides, same everywhere) | no | yes (usage + rollout) | yes (audit cadence) |
| Removes the dead code | yes: deterministic codemod on a branch, tests, commit | no (Flagsmith state only) | no | the agent edits | the agent edits, from a pattern table |
| A/B close-out: reads Flagsmith's result, ships only a clear winner, removes the losing branch from the code | yes (>= 95% chance, >= 100 users per arm; the agent never picks) | reads results at a 95% bar (its 3 tests kept the control); no code removal | reads results at 95%, pre-registered; ship and cleanup not covered | not in this skill | asks the user which variant won |
| Changes the flag platform | archive (+ ship winner, finish rollout), after approval | archive, after approval | creates and runs the experiment | no (left for later) | archive, after deploy |
| Dry-run plan with a content hash, re-checked live before writes | yes | dry run with before/after | no | no | no |
| Human approval | `fh approve` in an interactive terminal; the agent can't | Discord button / console + confirm code; agent tokens can't approve | a person approves each privileged step | in chat, for push/PR | in chat (optional hook) |
| SDK gate (`flagsmith eval --test`) before and after writes | yes, every environment | after the archive | no | no | no |
| Rollback | file written before the first write; `fh rollback <id>` | one-click roll back (un-archive) | not mentioned | no | no |
| Stalled rollout (envs disagree) | person picks finish/abandon, then converged and archived | not mentioned | n/a | n/a | asks which path stays |
| Automated tests | 42, real flagsmith CLI vs a mock API | live + unit (count not given) | Vitest/Playwright (count not given) | n/a | n/a |

## The agent loop (for teams that want it hands-off)

[`agent/hygiene_agent.py`](agent/hygiene_agent.py) runs a coding agent (Claude Code, headless) on the skill and keeps the person in the loop: it shows each agent turn, takes your answer, and when the agent asks for approval it runs `fh approve` on *your* terminal. The agent only hears whether you approved. Token use per turn is recorded.

```sh
python3 agent/hygiene_agent.py --repo ../acme-shop "Clean up the stale feature flags in this repo."
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```

42 tests. The end-to-end ones drive the real `flagsmith` binary against a local mock of the Flagsmith API ([tests/mock_flagsmith.py](tests/mock_flagsmith.py)), including:

- planted stale flag caught, and the same flag changed yesterday not caught;
- planted orphan caught, and a dynamic key (`` `new_${k}` ``) blocking it;
- `approve` refused without a terminal, wrong answer refused, edited plan refused, a flag flipped after approval refused, code still reading the flag refused, with zero writes in each case;
- A/B tests: a clear winner is shipped; 96% ships and 94% doesn't; too few users or a failed sample-ratio check doesn't; asking it to pick a winner is refused; a result that changes after approval is refused;
- the full job on the demo shop (incl. shipping the A/B winner), then rollback back to the exact snapshot.

## Repo map

```text
skills/flagsmith-flag-hygiene/   the skill (SKILL.md, scripts/, references/)
agent/hygiene_agent.py           agent loop with the human approval step
demo-app/                        acme-shop: 8 flags in Flagsmith, JS + Python + CI
tests/                           mock Flagsmith API + tests; seed_live.py seeds a real project
bench/                           recorded-session driver, run records, token summary, live reset, snapshot, delete guard
```

MIT licensed. Made by Swift Bot Labs.
