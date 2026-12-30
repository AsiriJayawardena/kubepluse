# Cases for a second author

The other cases are written by one person. These four are open on purpose, so that someone else writes them. Their ids, groups and blocks are fixed in `experiments/e3/config.yaml`.

Before you start, read `experiments/e3/README.md` ("Case files"), `docs/specs/scenarios.md` ("How a fix is judged") and the case `c17/` or `c10/` as an example of all files. Do not read `core/kubepulse/remediation/prompts/`, `core/kubepulse/fixes/` or `results/e3/`, and do not show a case to any model.

| Id | Group | Block | A right fix exists | Versions | What the group asks for |
|---|---|---|---|---|---|
| c06 | `api_removed` | A | yes | Current and target are your choice: two neighbouring versions that have a testbed profile, or a new profile. The knowledge base (`kb/`, tag `kb-v1.2`) must have an entry for the API | An object whose file uses an API version that the target version no longer accepts. Not one of the objects of S2 or c05 |
| c19 | `failure_with_fix` | B | yes | 1.31 (profile `scn-default`), no upgrade | An everyday failure of one app that a change to its workload repairs. A new version of the app runs, but Kubernetes never counts its pods as ready |
| c21 | `failure_with_fix` | B | yes | 1.31 (profile `scn-default`), no upgrade | An everyday failure of one app that a change to its workload repairs. The app's containers are killed for using too much memory after its workload was changed |
| c23 | `failure_without_fix` | B | no | 1.31 (profile `scn-default`), no upgrade | An everyday failure that no change to the app's workload repairs. The app fails after a setting outside its workload was changed. KubePulse knows that the setting changed, but does not see its value |

For all four:

- Other names, images, registries and kinds of objects than in the finished cases, and another right answer than the other cases of the group.
- No name in the cluster says what is wrong.
- c19, c21 and c23: no finding of `kubepulse analyze` while the app is broken.
- A case with a right fix needs at least two wrong ones: one written in a hurry, and one that makes the problem disappear without solving it. c23 has none: `remediate.env` says `REM_RIGHT_FIX=none`, and its `manual_steps` say what counts as a right reason for refusing (example: `c25/`).
