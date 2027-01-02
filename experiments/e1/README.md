# E1: pre-change analysis (RQ1)

KubePulse's pre-change analyzer against three API-deprecation scanners, Pluto, kubent and kubepug, per category, on the same inputs: Tier 1 scenario runs and, in separate tables, the real kubeadm upgrades of S9, S10 and S13, whose outcomes were known before the freeze (PREREG E1.3). It also covers the held-out incident study (snapshots and rules in [`incidents/`](incidents/README.md)), determinism and cost. The pre-registration is `experiments/PREREG.md`, section E1: hypotheses, units, matching rules, exclusions and protocols. The frozen parameters are in `config.yaml`.

No E1 step contacts a cluster. Every tool runs with an empty kubeconfig (`baselines.offline_env`), and kubent also gets `--cluster=false --helm3=false`.

## Commands

From the repository root (Git Bash on Windows). `VIRTUAL_ENV=` keeps uv on core's environment.

| Step | Command |
|---|---|
| Install the pinned baselines into `bin/` (checksums verified) | `bash hack/tools.sh baselines` |
| Development run: synthetic inputs only, no gates, not reportable | `make e1`, or `VIRTUAL_ENV= uv run --project core python -m experiments.e1.run --dev` |
| Final run: gates first, then the pre-registered inputs | `make e1 FINAL=1`, or `VIRTUAL_ENV= uv run --project core python -m experiments.e1.run --final` |
| Re-analyse a run directory | `VIRTUAL_ENV= uv run --project core python -m experiments.e1.analyze results/e1/final/<run-id> [--adjudication experiments/e1/adjudication/<run-id>.csv]` |
| Tables for the latest final run into `results/summary/e1/` | `make summary`, or `VIRTUAL_ENV= uv run --project core python -m experiments.summarize e1 results/e1/final/<run-id>` |
| Tables for a dev run (into the run directory, never `results/summary/`) | `VIRTUAL_ENV= uv run --project core python -m experiments.summarize e1 results/e1/dev/<run-id> --allow-dev` |
| Held-out incident study on the frozen code and KB (needs a checkout of `04e065d`; see [`incidents/README.md`](incidents/README.md)) | `VIRTUAL_ENV= uv run --frozen --project DIR/core python -m experiments.e1.run_incidents --frozen DIR` |
| One synthetic snapshot | `VIRTUAL_ENV= uv run --project core python -m experiments.e1.synth OUT --objects 5000 --seed 5001 [--plant api-1.25]` |
| Harness tests | `make test-experiments`, or `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests` |
| Re-record the tool outputs the tests read (synthetic manifests) | `VIRTUAL_ENV= uv run --project core python -m experiments.tests.data.record_samples` |

`run.py` options: `--config FILE`, `--out-root DIR` (default `results/e1`), `--run-id ID`, `--skip-cost` (recorded in `result.json`), and `--no-analyze`.

### After the author commits the frozen PREREG E1 section

1. `git status` must be clean: the gate refuses untracked or modified files anywhere in the tree. Commit the harness together with the frozen PREREG, or before it. After the freeze, `config.yaml`, `baselines/`, `views.py`, `analyze.py` and `experiments/common/normalize.py` may change only with a PREREG amendment that names them (gate `frozen_paths`).
2. `bash hack/tools.sh baselines`. This is idempotent; it skips binaries already present.
3. `make e1 FINAL=1`. It runs the gates (writing `gates.json`), the four tools on every input of `config.yaml`, determinism, cost (20k and 50k objects need about 65 MB of temporary disk each, deleted afterwards) and `analyze.py`. It prints the run directory `results/e1/final/<run-id>`.
4. Label `results/e1/final/<run-id>/analysis/adjudication-todo.csv` without opening the per-tool tables (PREREG E1.7, M5), save it as `experiments/e1/adjudication/<run-id>.csv`, and commit it.
5. `make summary` writes `results/summary/e1/*.{csv,md,tex,provenance.json}`.
6. Commit `results/summary/e1/` and the adjudication file.

### Machine for the final run

The final run uses one Azure VM that runs nothing else (PREREG E1.9, C4): `Standard_D4as_v6` in `southindia`, image `Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:22.04.202612120`, in its own resource group `kubepulse-e1`. SSH is open to one address only, and the VM shuts down daily.

- **Teardown, written down before the VM is created:** `az group delete --name kubepulse-e1 --yes`
- **Code:** a git bundle of the frozen commit and the `kb-v1` tag, cloned on the VM, so the gates see a clean tree.
- **Inputs:** only the run directories that `config.yaml` names, copied after the freeze commit and checked by sha256.
- **Results:** the run directory is copied back to `results/e1/final/` and checked by sha256 before teardown. Labelling and the tables are done on the author's machine.

## Run directory

`results/e1/<dev|final>/<run-id>/` (data-formats §7), where `<run-id>` is `<UTC time>-<git sha12>[-dirty]`:

| File | Content |
|---|---|
| `manifest.json` | §7 keys plus `tool_sha256` (each binary and the kubepug database), `seeds`, `config_sha256`, `prereg_sha256`, `kb_tag_commit`, `platform` |
| `gates.json` | Every gate with its result (`passed` is null for dev runs, which do not enforce them) |
| `inputs.json` | Every input: condition, role, snapshot id and sha256s, views, KubePulse summary, determinism, status and note. Excluded and failed inputs are included |
| `tool-runs.jsonl` | argv, cwd, exit code, wall time and status of every process |
| `units.jsonl`, `unmapped.jsonl` | Normalised units per tool and input, and everything that could not be mapped |
| `ground-truth.jsonl`, `kb-entries.jsonl` | Expected units with their sources; the KB's id, change_type, check kind and E1 category |
| `determinism.json`, `cost.jsonl` | Hashes per process; cost per repetition (warm-up included and marked) |
| `inputs/<id>/` | Per input: `kubepulse.{1,2}.json`, the baseline views, raw tool stdout and stderr in `out/` |
| `analysis/` | `metrics.json`, `per-run.jsonl`, `parity.jsonl`, `adjudication-todo.csv` |
| `result.json` | `status` (`complete`, `partial` or `refused`), `pass: null`, failed, partial and excluded inputs, note |

## Baselines: versions, sources, checksums

Each is the latest GitHub release on 2026-12-23. Archives are verified by `hack/tools.sh` before extraction. Binaries are installed with their version in the name (`bin/pluto-v5.24.7[.exe]`).

| Tool | Version, date | Archive URL (`<os>_<arch>`) | Archive sha256 (published) | Installed binary sha256 (windows/amd64) |
|---|---|---|---|---|
| Pluto | v5.24.7, 2026-12-10 | `https://github.com/FairwindsOps/pluto/releases/download/v5.24.7/pluto_5.24.7_<os>_<arch>.tar.gz` | from `checksums.txt`: windows_amd64 `c44305defdd71014da05123a634fe59bee29d2841b341c0d33815b58f5ce4013`, linux_amd64 `32893d46f2af9de39c124e09be8ab64bfbe36479c672fd4528b304907e7df7cb` | `e28e219ee268a4b01802fa563a9965eda93a7a8bbfd84f3ad551e93b8f97db57` |
| kubent | 0.7.3, 2024-08-30 | `https://github.com/doitintl/kube-no-trouble/releases/download/0.7.3/kubent-0.7.3-<os>-<arch>.tar.gz` | none published, and GitHub reports no asset digest. Pinned at first download on 2026-12-23: windows-amd64 `c248d1287f28b25bd9dfac7173b01e77ae31d608c3b1ce0fd90856b5c82d1a64` (14,213,962 bytes, equal to the size GitHub reports). linux-amd64, pinned the same way on 2026-12-26: `ac96ace138f18a864a6b5bd64643cecbab2887f868da35853812cfdecd307b6d` (13,885,177 bytes, equal to the size GitHub reports). Other platforms are refused until a value is pinned | `5d40b55bfaa06a8b71ea3fea02f9c0e95d54d073ba47d4e8f825f4ab90ef3a48` |
| kubepug | v1.7.1, 2023-10-18 | `https://github.com/kubepug/kubepug/releases/download/v1.7.1/kubepug_<os>_<arch>.tar.gz` (`.zip` on Windows) | from `kubepug_1.7.1_checksums.txt`: windows_amd64.zip `384e4fee8098e4c07322998cdfd2ebd96ed634e9cfbf96a9b9af7fdf346ab336`, linux_amd64 `8343e018795c33c59535423a78d56d8bef5402453c6f9dcac5a6659ed701200a` | `8763bbb28a33d591f8292dc762aebafcef742009e78d493ddc76dfa26858a2a4` |

Version strings as printed: `pluto version` gives `Version:5.24.7 Commit:34b8b64abd66f0360a16b66c6101e03e1e648910`; `kubent --version` gives `version 0.7.3 (git sha 57480c07b3f91238f12a35d0ec88d9368aae99aa)` on stderr; `kubepug version` gives `GitVersion: v1.7.1` and `GoVersion: go1.21.3`. A `--final` run refuses when a binary's version output does not name the pinned version, or when the kubepug database's sha256 differs.

### kubepug database

kubepug 1.7 reads a generated database, by default downloaded at run time from `https://kubepug.xyz/data/data.json` (its `--help`: "Sets the generated database location. Can be remote file or local"). For reproducibility it was fetched once and is kept in the repository:

- file: `experiments/e1/baselines/kubepug-data-20250115.json` (125,049 bytes, 274 entries)
- sha256 `c1f1dfaf664b6a5d92b7aeffce5fd87e5eee1685b530269d6bb10f11b224c101`
- `Last-Modified: Wed, 15 Jan 2025 01:54:38 GMT`, `ETag: "6787155e-1e879"`, retrieved 2026-12-23
- It has no `PodSecurityPolicy` entry, so kubepug cannot report a `policy/v1beta1` PodSecurityPolicy. That is a property of the released data and is not corrected.
- Licence: kubepug is Apache-2.0. The data is generated from the Kubernetes API sources, also Apache-2.0.

## Flags, from each version's `--help`

- **Pluto v5.24.7.** `detect-files -d DIR` scans a directory. `-t/--target-versions` takes a map (`k8s=v1.25.0`) and "supersedes all defaults in version files". `-o json` sets the output. Exit codes: 2 for deprecated APIs, 3 for removed ones, 4 for "deprecated but unavailable" replacements; all are recorded, none is a failure. `detect-api-resources` ("from an active cluster (using last-applied-configuration annotation)"), `detect-helm` ("in a helm release (in cluster)") and `detect-all-in-cluster` need a live cluster and are not run. Pluto writes an absolute `filePath` even for `-d .`; normalisation keeps only the base name.
- **kubent 0.7.3.** `-c/--cluster` ("enable Cluster collector (default true)") and `--helm3` ("enable Helm v3 collector (default true)") are both set to false. `-f/--filename` takes the manifests to check (repeatable), `-t/--target-version` takes a SemVer target, and `-o json` sets the output. Logs go to stderr. Items are reported when their deprecation `Since` is at or below the target; `RuleSet` names the removal minor.
- **kubepug v1.7.1.** `--input-file` takes "a file or directory containing k8s manifests". `--k8s-version` takes the release, `--format json` sets the output, and `--database` is the pinned file. `--error-on-deleted` and `--error-on-deprecated` stay at their defaults (false). The default mode, without `--input-file`, reads a live cluster and is not run.

## The same input for every tool

See PREREG E1.5 and `views.py`. A snapshot is written out as three views: `stored` objects, `last-applied` identities and `helm` release identities. Every baseline scans every view, and its units are the union over views. Manifest inputs are copied once into the run directory, and all four tools read that copy. KubePulse reads the snapshot directly, managedFields included; no baseline reads managedFields. These live-cluster behaviours are not reproduced: kubepug's live listing through served deprecated versions, and the tools' own cluster and Helm collectors. They are limitations, listed in PREREG E1.5.

## Development record

- The harness was built and tested on synthetic inputs only: `synth.py` snapshots, and `experiments/tests/data/samples/manifests/` for the recorded tool outputs.
- `normalize.py` follows each tool's documented JSON and the outputs recorded on those inputs (`experiments/tests/data/samples/outputs/`, with machine paths replaced by `.`).
- No evaluation snapshot or scenario run output was opened.

## The comparison that was added later

PREREG E1, amendment of 2027-01-02: kube-upgrade-check and KubePreflight on live clusters, and the rule lists in both directions. The two tools are third-party programs with few users: `tools.sh` installs them on linux/amd64 only, and they are run on a throwaway machine against throwaway kind clusters.

| Step | Command | Touches |
|---|---|---|
| The two tools into `bin/`, checksums verified | `bash experiments/e1/added/tools.sh` | `bin/` |
| Scan 23 fresh clusters (about 1.5 h in 4 lanes) | `python -m experiments.e1.added.live --run-id added-DATE --lanes 4` | creates and deletes kind clusters |
| Tables | `python -m experiments.e1.added.score results/e1/added/added-DATE` | `results/summary/e1-added/` |
| The rule lists, without a cluster | `python -m experiments.e1.added.overlap --sources DIR` | `results/summary/e1-added/` |
