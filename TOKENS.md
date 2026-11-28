# Token measurements

## Headline

| Run (same job, same project) | Fresh context + output | Full session incl. cached re-reads |
|---|---|---|
| **Demo run (run 1), with the skill** | **21,792** | **424,408** |
| Run 1, without the skill | 33,902 (+56%) | 630,043 (+48%) |
| Run 2, with the skill | 18,556 | 338,140 |
| Run 2, without the skill | 34,659 (+87%) | 685,641 (+103%) |
| **Mean of 2 runs, with / without** | **20,174 / 34,281 (-41%)** | **381,274 / 657,842 (-42%)** |

Run 1 is the session shown in the demo video. With the skill it used 36% fewer fresh tokens and 33% fewer
tokens over the full session (424,408 vs 630,043), and it finished the whole job. n = 2 runs per case,
so treat the percentages as indicative, not precise.

## What the two measures mean

All numbers are the `usage` block that Claude Code returns for each turn (`claude -p --output-format json`),
summed over the turns. Nothing is estimated.

| Measure | Formula | Why show it |
|---|---|---|
| Fresh context + output | `input_tokens + cache_creation_input_tokens + output_tokens` | What the work added to the context. Each token is counted once. |
| Full session | the above `+ cache_read_input_tokens` | Every model call re-reads the cached conversation; this counts those re-reads too. It grows with the number of tool calls. |

## Benchmark: skill vs no skill on the same job

Setup: Claude Code 2.1.332, model `claude-opus-5-5`, headless, user settings and MCP servers off
(`--setting-sources project,local --strict-mcp-config`), `gh`, `git push` and `git remote` blocked in run 2
(allowed in run 1; nothing was pushed because the repo had no remote). Same repo ([demo-app](demo-app/), fresh git copy each
run), same Flagsmith Cloud project (free plan, Development + Production), same first message: *"Clean up the
stale feature flags in this repo. Our policy: a flag unchanged for 10 minutes counts as stale (this is a demo
project)."* The person's replies were typed by [bench/drive.py](bench/drive.py), which runs
[agent/hygiene_agent.py](agent/hygiene_agent.py) on a pseudo-terminal: "finish recommendations_v2", then
"Yes, go ahead" (or `approve` when the skill asked for its approval). Raw records: [bench/runs/](bench/runs/).

| | With skill, run 1 | With skill, run 2 | Without, run 1 (turns 1-5) | Without, run 2 |
|---|---|---|---|---|
| Agent turns | 3 | 3 | 5 | 5 |
| Fresh context + output | 21,792 | 18,556 | 33,902 | 34,659 |
| Full session (incl. cache reads) | 424,408 | 338,140 | 630,043 | 685,641 |
| Agent time | 106 s | 96 s | 116 s | 118 s |
| Files rewritten | 8 | 8 | 6 | 6 |
| Flags whose code was removed | 4 of 4 (15 reads) | 4 of 4 (15 reads) | 2 of 4 | 3 of 4 |
| Value flag (`free_shipping_threshold=50`) inlined | yes | yes | no | no |
| CI gate (`flagsmith eval new_checkout --test &&`) cleaned | yes | yes | yes | no (left, with a warning) |
| Stalled rollout settled in Flagsmith | yes, after approval | yes, after approval | no | no (code moved to v2 while Production stayed off) |
| Flags archived in Flagsmith | 6 of 6 | 6 of 6 | 2 (orphans) | 0; 2 orphans **deleted** |
| Gates before Flagsmith writes | TTY approval, plan hash, live re-check, eval --test before and after | same | asked in chat | asked in chat |
| Rollback | file written first; live rollback verified (18 writes) | file written first; live rollback verified | none | none (deletion can't be undone) |
| Whole job done | yes | yes | partly | partly |

The first no-skill run went on to 8 turns, because the scripted person kept saying "Yes, go ahead" while the
agent asked for a repository URL. Turns 6-8 added 1,543 fresh tokens and 119,245 cached re-reads
(35,445 / 750,831 for all 8 turns). Run 2 was capped at 5 turns.

## Size of the skill (tokenizer count of the files)

tiktoken `cl100k_base` (`python3 bench/measure_tokens.py`), a close proxy for Claude's tokenizer, not the same one.

| What | When it is in context | Tokens |
|---|---|---|
| name + description | always, for skill discovery | 196 |
| SKILL.md | when the skill is activated | 1,011 |
| references/safety.md, codemod.md, cli.md | only if opened | 662, 419, 400 |
| `fh scan` output for the demo project (9 flags, 2 environments) | per scan | 204 |

In run 1 the scripts made 57 Flagsmith CLI calls returning 10,965 bytes of JSON (already cut down with `--jq`);
the model saw only the summary lines the scripts printed.

Caveats: n = 2 per case. Claude Code's own system prompt and tool definitions are in every turn of both cases.
The demo flags were minutes old, hence the 10-minute policy.
