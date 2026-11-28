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
| Eval gate | `flagsmith eval <flag> -e <key> --test` (exit 0 = on) |
| Converge a stalled rollout | `flagsmith flag update <flag> -e <key> --enable\|--disable [--value v --type t] --yes` |
| Archive / restore | `flagsmith feature update <flag> --archive` / `--unarchive` |

A scan of a 3-environment project is 10 CLI calls, run in parallel. Every call is logged to
`.flag-hygiene/calls.log` (arguments, exit code, bytes; never credentials).
