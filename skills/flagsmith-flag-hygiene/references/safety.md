# Safety model

What can change production, and what stops it.

| Step | Writes to Flagsmith? | Gate |
|---|---|---|
| `fh scan`, `fh plan` | No | Read-only CLI calls. `plan` is a dry run. |
| `fh code`, `fh verify` | No | Local git branch only; refuses on a dirty tree. |
| `fh approve <id>` | No | Needs an interactive terminal. A person types the plan id. |
| `fh apply <id>` | Yes | Six checks below, then writes in a fixed order. |
| `fh rollback <id>` | Yes | Can only restore the snapshot taken before apply. |

`fh apply` refuses unless all of these hold:

1. **Plan unedited.** The plan id is the sha256 of its content; an edited plan no longer hashes to its id.
2. **Approved by a person.** `approval-<id>.json` exists, matches the plan file's sha256 and is under 24 h old.
   It is only written by `fh approve` from a TTY. Agents run commands without one, so they can't approve.
3. **Code first.** No code in the repo (HEAD, or the `flag-hygiene/<id>` branch) still reads the flags.
4. **No change since the plan.** Every flag is re-read in every environment and must match the plan's
   snapshot, with no new segment or identity overrides.
5. **Eval gate.** `flagsmith eval <flag> -e <env> --test` (what an SDK actually gets) must agree with
   the snapshot in every environment, before the writes and again after them.
6. **Rollback first.** `rollback-<id>.json` and `rollback-<id>.sh` are written before the first write.

Writes stop at the first error, and the output says how to undo what ran.

A/B tests (`A/B` lines):

- The result comes from Flagsmith Experimentation (`experiments/<id>/results/`: chance to win, lift, users per arm).
- A winner ships only with >= 95% chance to win and >= 100 users in every arm, and not when the sample-ratio
  test fails (p < 0.01). Anything else is "no clear winner" and the flag is kept. `--resolve` on an A/B flag is refused:
  the skill never picks a winner.
- `apply` re-reads the result and refuses if the winner changed. It completes the experiment with the winner
  (`experiments/<id>/complete/`), serves the winning value in every environment with variant weights at 0, checks
  that with `flagsmith eval --identity ... --test`, then archives. Completing an experiment can't be undone;
  rollback restores the flag's values and weights.

Other guards:

- The CLI wrapper (`fhlib/cli.py`) raises on any write command unless it is called from apply or
  rollback. The only writes are `flag update` (converge a stalled rollout) and `feature update --archive`.
  Nothing is ever deleted.
- Flags with a permanent tag, multivariate variants, segment or identity overrides, a change inside
  the threshold, or a possible dynamic key in code (`` isFeatureEnabled(`promo_${x}`) ``) are kept.
  Missing data means keep.
- Archiving is project-wide, so it counts as a Production change. Archived flags keep serving their
  last state, so code still running in old deploys is not affected.
- Credentials never pass through the skill. The CLI reads them from its keychain or `FLAGSMITH_*`
  variables. Error text is redacted before it is shown.

Limits, honestly: the TTY check stops a well-behaved agent from approving its own plan. It is not a
sandbox against a hostile process on the same machine that fakes a terminal. For that, run apply in
CI with OIDC and a protected environment, where approval is a reviewer's click.
