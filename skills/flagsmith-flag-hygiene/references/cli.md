# Flagsmith CLI calls used

All reads use `--json` with a `--jq` projection so only the needed fields come back.

| Purpose | Command |
|---|---|
| Bound project and API | `flagsmith config --jq '{p:.project.value,u:.apiUrl.value}'` |
| Project + stale threshold | `flagsmith project get <p> --jq '{id,name,d:.stale_flags_limit_days}'` |
| Environments | `flagsmith environment list --jq '[.[]\|{n:.name,k:.api_key,id:.id}]'` |
| State per environment | `flagsmith flag list -e <key> --jq '[.[]\|{f:.feature,e:.enabled,v:.value,so:.segment_overrides,io:.identity_overrides}]'` |
| Last change per flag | `flagsmith api api/v1/environments/<key>/featurestates/ --jq '...{f:.feature,u:.updated_at}'` |
| Tags, variants, ids | `flagsmith api api/v1/projects/<id>/features/?is_archived=false --jq ...` |
| Permanent tags | `flagsmith api api/v1/projects/<id>/tags/ --jq '...select(.is_permanent)...'` |
| A/B tests | `flagsmith api api/v1/environments/<key>/experiments/` and `.../<id>/results/ --jq '...chance_to_win, lift, n'` |
| Ship the winner | `flagsmith api .../experiments/<id>/complete/ -F rollout_decision=variant -F rollout_variant=<id>`, then `flag update <flag> -e <key> --value <winner> --weight <variant>=0 --yes` |
| Eval gate | `flagsmith eval <flag> -e <key> --identity fh-eval-gate --test` (exit 0 = on; value checked after an A/B ship) |
| Converge a stalled rollout | `flagsmith flag update <flag> -e <key> --enable\|--disable [--value v --type t] --yes` |
| Archive / restore | `flagsmith feature update <flag> --archive` / `--unarchive` |

A scan is 4 + 3 calls per environment (+1 per running A/B test), run in parallel. Every call is logged to
`.flag-hygiene/calls.log` (arguments, exit code, bytes; never credentials).
