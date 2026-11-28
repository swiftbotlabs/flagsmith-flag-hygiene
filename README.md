# flagsmith-flag-hygiene

**An Agent Skill that pays off feature-flag debt in Flagsmith, end to end, and never touches production without a person's sign-off.**

It finds the flags you can retire, removes their dead code on a branch, and archives them with the Flagsmith CLI after you approve, with a rollback ready.

![A coding agent cleaning flag debt with the skill](docs/img/hero.png)

- **Finds** stale flags (same state everywhere, unchanged for N days), orphaned flags (no code reads them), stalled rollouts (environments disagree and nobody touched it), and flags your code reads that Flagsmith doesn't have.
- **Removes the dead code** with a deterministic codemod for JS/TS, Python and CI gates, then runs your tests.
- **Stops and asks.** Flagsmith writes need `fh approve <id>`, typed by a person in a terminal. The agent can't do it.
- **Undoable.** A rollback file restores every flag and environment value it changed.

Built on the free Flagsmith CLI, so it works on the free plan (tested on Flagsmith Cloud) and against self-hosted instances. Flagsmith's built-in stale-flag tagging needs the Scale-up plan.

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

Against a Flagsmith Cloud project (two environments) and the [demo shop](demo-app/) in this repo:

```text
RUN_OUTPUT_PLACEHOLDER
```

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

TOKENS_PLACEHOLDER

Method and raw numbers: [TOKENS.md](TOKENS.md).

## The agent loop (for teams that want it hands-off)

[`agent/hygiene_agent.py`](agent/hygiene_agent.py) runs a coding agent (Claude Code, headless) on the skill and keeps the person in the loop: it shows each agent turn, takes your answer, and when the agent asks for approval it runs `fh approve` on *your* terminal. The agent only hears whether you approved. Token use per turn is recorded.

```sh
python3 agent/hygiene_agent.py --repo ../acme-shop "Clean up the stale feature flags in this repo."
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```

31 tests. The end-to-end ones drive the real `flagsmith` binary against a local mock of the Flagsmith API ([tests/mock_flagsmith.py](tests/mock_flagsmith.py)), including:

- planted stale flag caught, and the same flag changed yesterday not caught;
- planted orphan caught, and a dynamic key (`` `new_${k}` ``) blocking it;
- `approve` refused without a terminal, wrong answer refused, edited plan refused, a flag flipped after approval refused, code still reading the flag refused, with zero writes in each case;
- the full job on the demo shop, then rollback back to the exact snapshot.

## Repo map

```text
skills/flagsmith-flag-hygiene/   the skill (SKILL.md, scripts/, references/)
agent/hygiene_agent.py           agent loop with the human approval step
demo-app/                        acme-shop: 8 flags in Flagsmith, JS + Python + CI
tests/                           mock Flagsmith API + tests; seed_live.py seeds a real project
bench/                           token measurement and the recorded session driver
```

MIT licensed. Made by Swift Bot Labs.
