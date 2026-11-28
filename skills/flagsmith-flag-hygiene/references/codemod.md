# What the codemod rewrites

`fh code` keeps the behaviour Flagsmith serves today and deletes the rest. It understands the
Flagsmith SDK call shapes below (any receiver: `flags.`, `this.flags.`, `client.`):

| Language | Read | Rewritten to |
|---|---|---|
| JS/TS | `if (x.isFeatureEnabled('f')) {A} else {B}` | `A` (on) or `B` (off), re-indented |
| JS/TS | `if (!x.isFeatureEnabled('f'))`, `&&`/`||` with a literal | simplified, then as above |
| JS/TS | `x.isFeatureEnabled('f') ? A : B` | `A` or `B` |
| JS/TS | `x.getFeatureValue('f') ?? 75` | the served value, e.g. `50` |
| Python | `if x.is_feature_enabled("f"):` / `elif` / `else` | the kept block (ast based) |
| Python | `a if x.is_feature_enabled("f") else b` | `a` or `b` |
| Python | `x.get_feature_value("f")` | the served value literal |
| Tests | `f: true,` stub entries on their own line | line removed |
| JS/TS | `x.getExperimentFlag('f', id).value === 'buy_now' ? A : B` | the winner's branch |
| Python | `if c.get_experiment_flag("f", identifier=u).value == "buy_now":` | the winner's block |
| CI | `flagsmith eval f --test && ./deploy.sh` | `./deploy.sh` (flag on) |

Also recognised: `hasFeature`, `getValue`, `isEnabled`, `is_enabled`, `get_value`.

After rewriting, it lists anything left for you:

- `ref  file:line` a mention it couldn't prove safe to rewrite (e.g. a flag name in a config map).
- `dead name (file)` a function that is no longer called because its branch was removed.

`fh verify --prune` deletes the listed dead functions (top-level declarations only). Edit only the `ref` lines
yourself, then `fh verify`, which re-checks, runs the tests and commits.
