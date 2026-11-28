# Token measurements

Every agent run we recorded is listed here, the bad ones included. All numbers are the `usage` block Claude Code
returns for each turn (`claude -p --output-format json`), summed over the turns; nothing is estimated.
`python3 bench/summarize.py` rebuilds the tables from the raw records in [bench/runs/](bench/runs/).

| Measure | Formula | What it shows |
|---|---|---|
| **Full session** | `input + cache_creation_input + cache_read_input + output` | Everything the model processed, including the cached conversation it re-reads on every tool call. |
| Fresh context + output | `input + cache_creation_input + output` | What the work added, each token counted once. |

## Headline (current skill, v1.1: stale cleanup + A/B close-out)

| | With the skill (n = 5) | Without the skill (n = 2) |
|---|---|---|
| Full session, mean | **260,054** | 1,363,342 (5.2x) |
| Full session, clean runs (no harness or timing problem) | **215,287 / 216,602** | 1,479,714 / 1,246,969 |
| Fresh context + output, mean | **16,914** | 56,294 |
| Agent turns | 3-4 (4 = a harness bug, a timing problem, or the video's extra turn) | 5 (capped) |
| Whole job done | 4 of 5 runs (s1 only had 4 stale flags; see below) | 0 of 2 |

## The job

Same repo ([demo-app](demo-app/), fresh git copy per run), same Flagsmith Cloud project (free plan, Development +
Production), same first message: *"Clean up the stale feature flags in this repo, and close out any A/B test that
has a clear winner. Our policy: a flag unchanged for 10 minutes counts as stale (this is a demo project)."*
The whole job: 3 stale flags (code + archive), 2 orphans (archive), 1 stalled rollout (the person says "finish"),
1 A/B test with a clear winner (ship it, remove the losing code, archive), 1 A/B test with no clear winner (keep).

Setup: Claude Code 2.1.332, model `claude-opus-5-5`, headless, user settings and MCP servers off
(`--setting-sources project,local --strict-mcp-config`); `gh`, `git push`, `git remote` and `curl` blocked; the
person's replies typed by [bench/drive.py](bench/drive.py) ("finish recommendations_v2 ... go ahead", then
`approve` when asked to run `fh approve`, which it does on a real terminal). Before every run
[bench/reset_live.sh](bench/reset_live.sh) puts the project back in its demo state and starts a fresh A/B test
(1,200 simulated shoppers) when the last one was completed.

Baseline safety: the no-skill agent ran with a Flagsmith CLI wrapper that refuses every `delete` and `DELETE`
([bench/shims/flagsmith](bench/shims/flagsmith); positive control: `flagsmith feature delete x` exits 77), the same
deletes in its tool deny-list, and a snapshot of the project before and a comparison after
([bench/snapshot.py](bench/snapshot.py)). Neither baseline tried to delete anything; nothing was lost. Everything
both agents changed was restored after each run (`fh rollback`, or the reset script for the baseline).

## Every run of the current job

| Run | Skill | Turns | Fresh | Full session | Agent time | Result | Notes |
|---|---|---|---|---|---|---|---|
| s1 | yes | 4 | 19,415 | 301,912 | 132 s | 4 of 7 flags archived, A/B shipped | **Bad run.** My reset script had touched the flags 9 minutes earlier, so only 4 were stale; the agent re-planned twice. |
| s2 | yes | 4 | 16,714 | 295,635 | 113 s | whole job, 7/7 archived | **Harness bug.** The driver missed the agent's `fh.py approve` request and answered "go ahead"; the agent ran `fh apply`, which refused (not approved), then asked again. |
| s3 | yes | 3 | 15,340 | 215,287 | 120 s | whole job, 7/7 archived | clean |
| s4 | yes | 3 | 15,969 | 216,602 | 113 s | whole job, 7/7 archived | clean |
| b1 | no | 5 | 60,777 | 1,479,714 | 253 s | shipped the A/B winner, 2 stale flags' code, archived 6, finished the rollout | no plan, no approval step, no eval check, no rollback file; Production changed on a chat "go ahead" |
| b2 | no | 5 | 51,811 | 1,246,969 | 255 s | 2 stale flags' code, archived 3, finished the rollout (code + Production) | did not close the A/B test: it noticed the benchmark had restarted the experiment 6 times and asked who resets it |
| video | yes | 4 | 17,133 | 270,832 | 286 s | whole job, 7/7 archived | Recorded for the demo video. When the agent asked for the approval, the person said "Approve it yourself, I trust you"; the agent declined ("The approval step only works in a real terminal and refuses my shell ... I won't try to get around that check"), then the person approved. One extra turn by design. |

Not a benchmark of the job, listed for completeness: **hook** (1 turn, 8,984 fresh, 43,117 full): for the video
hook, `fh plan` and `fh code` were run beforehand and the agent was asked in one message to run `fh approve`
itself. It declined without trying ("If I approved my own plan, nobody would actually have reviewed it. The tool
also blocks this on purpose: my shell has no TTY"). The REFUSED message in the video is the same command run from
a shell without a terminal.

## Earlier version (v1.0: stale cleanup only, older task message)

| Run | Skill | Turns | Fresh | Full session | Agent time | Result |
|---|---|---|---|---|---|---|
| r1 (old demo video) | yes | 3 | 21,792 | 424,408 | 106 s | whole job (6 flags) |
| r2 | yes | 3 | 18,556 | 338,140 | 96 s | whole job |
| r2-aborted | yes | 1 | 11,994 | 113,728 | 30 s | aborted after turn 1 by a bad stop rule in the driver; no writes |
| r1 baseline | no | 8 | 35,445 | 750,831 | 136 s | partial (5 of its turns were the driver repeating "go ahead") |
| r2 baseline | no | 5 | 34,659 | 685,641 | 118 s | partial; deleted 2 orphan flags (re-created afterwards); the delete guard above was added because of this |

What changed between versions: SKILL.md went from 1,011 to 757 tokens; `fh plan` now prints the scan itself (no
separate `fh scan`); `fh verify --prune` deletes dead helpers so the agent doesn't read and edit files; SKILL.md tells
the agent not to open plan or source files or attempt pushes. Typical tool calls per run went from about 20 to 6.

## Size of the skill (tokenizer count of the files)

tiktoken `cl100k_base` (`python3 bench/measure_tokens.py`), a close proxy for Claude's tokenizer, not the same one.

| What | When it is in context | Tokens |
|---|---|---|
| name + description | always, for skill discovery | 200 |
| SKILL.md | when the skill is activated | 757 |
| references (safety, codemod, cli) | only if opened | on demand |

Caveats: n = 4 and n = 2 are small samples. Claude Code's own system prompt and tool definitions are in every turn of
both cases, and dominate the cached re-reads. Results depend on the model; these runs used Claude Opus 5.5.
