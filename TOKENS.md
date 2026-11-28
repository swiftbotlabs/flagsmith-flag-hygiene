# Token measurements

Two kinds of numbers, measured two ways.

## 1. Size of the skill (tokenizer count of the files)

Counted with tiktoken `cl100k_base` (`python3 bench/measure_tokens.py`). That is a close proxy for
Claude's tokenizer, not the same one.

| What | When it is in context | Tokens |
|---|---|---|
| name + description (frontmatter) | always, for skill discovery | 196 |
| SKILL.md | when the skill is activated | 1,011 |
| references/safety.md | only if the agent opens it | 662 |
| references/codemod.md | only if the agent opens it | 419 |
| references/cli.md | only if the agent opens it | 400 |
| `fh scan` output for the demo project (9 flags, 2 environments) | per scan | 204 |

All the Flagsmith data goes through the scripts, not the model: in the demo run the scripts made 57
Flagsmith CLI calls returning 10,965 bytes of JSON (already cut down with `--jq`), and the model saw
only the few summary lines the scripts printed.

## 2. A real agent run, with and without the skill (usage reported by the model API)

Same repo ([demo-app](demo-app/)), same Flagsmith Cloud project, same first message:
*"Clean up the stale feature flags in this repo. Our policy: a flag unchanged for 10 minutes counts
as stale (this is a demo project)."* Claude Code 2.1.332, model `claude-opus-5-5`, headless
(`claude -p --output-format json`), user settings and MCP servers off
(`--setting-sources project,local --strict-mcp-config`). The person's replies were typed by
[bench/drive.py](bench/drive.py), which runs [agent/hygiene_agent.py](agent/hygiene_agent.py) on a
pseudo-terminal. The numbers are summed from the `usage` block Claude Code returns for each turn.
Raw records: [bench/runs/](bench/runs/).

| | With the skill | Without the skill (turns 1-5) | Without (all 8 turns) |
|---|---|---|---|
| Agent turns | 3 | 5 | 8 |
| New context (input + cache writes) | **16,697** | 25,970 | 26,933 |
| Output tokens | **5,095** | 7,932 | 8,512 |
| New context + output | **21,792** | 33,902 | 35,445 |
| Cache reads (context re-read on each model call) | 402,616 | 596,141 | 715,386 |
| Everything | 424,408 | 630,043 | 750,831 |
| Job done | all 6 flags: code removed, stalled rollout finished, archived, rollback file | 2 of 6 flags' code removed, 2 orphans archived; stalled rollout and value flag left; no rollback file | same |

The token count we quote for the demo run is **21,792** (new context + output, all three turns).
Counting the cached context re-read on every model call too, it is 424,408.

Turns 6-8 of the baseline are the scripted person repeating "Yes, go ahead" while the agent asked for
a repository to push to, so the fair comparison is turns 1-5: **36% fewer tokens with the skill**
(new context + output), while finishing the whole job instead of a third of it.

Caveats: one run each, so expect some variance. Claude Code's own system prompt and tool definitions
are part of every turn's context in both runs.
