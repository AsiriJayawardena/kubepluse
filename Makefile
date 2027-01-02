# KubePulse developer entry points. Commands are documented in AGENTS.md ("Commands").
# Requires GNU make and bash. On Windows use Git Bash (or run the underlying commands).
#
# Ownership: each target calls a script owned by one component, so this file rarely changes.
#   guard-test        .claude/hooks/tests            (cluster guard)
#   test-core         core/                          (graph-engineer, core-service-engineer, ...)
#   test-core-*       hack/affected-tests.py, core/  (subsets of the core suite while working)
#   test-agent        agent/                         (node-agent-engineer)
#   test-ui           ui/                            (ui-engineer)
#   test-chart        hack/check-chart.sh            (platform-engineer)
#   test-testbed      testbed/tests/run.sh           (scenario-engineer)
#   test-experiments  experiments/tests              (eval-analyst)
#   e1-e3, summary    experiments/                   (eval-analyst)
#   install/uninstall hack/install.sh                (platform-engineer)
#   images            hack/images.sh                 (platform-engineer)

SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-print-directory

PROFILE ?= default
CONTEXT ?=
S ?=
ARGS ?=
OUT ?=
BASE ?=
PKG ?=
FINAL ?=
BIN := $(CURDIR)/bin
export PATH := $(BIN):$(PATH)

# python3 may be the Microsoft Store stub on Windows; pick the first interpreter that works.
PYTHON ?= $(shell for p in python3 python py; do $$p -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1 && { echo $$p; break; }; done)

.PHONY: help
help: ## List targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- prerequisites
.PHONY: doctor tools
doctor: ## Check prerequisites for the testbed and the toolchains
	bash testbed/doctor.sh

tools: ## Install pinned helm, kubeconform, golangci-lint and kind v0.20.0 into bin/
	bash hack/tools.sh

# ---------------------------------------------------------------- tests
.PHONY: test guard-test test-core test-core-affected test-core-quick test-core-pkg test-agent test-ui test-chart test-testbed test-experiments
test: guard-test test-core kb-validate test-agent test-ui test-chart test-testbed test-experiments ## Run every component's tests and linters

guard-test: ## Cluster guard hook tests
	$(PYTHON) -m unittest discover -s .claude/hooks/tests -v

test-core: ## Core: the full pytest suite, ruff, mypy (the gate before a commit)
	cd core && uv run pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy kubepulse

test-core-affected: ## Core: only the test folders the changes can break, with fan-out (BASE=ref: since the merge base)
	$(PYTHON) hack/affected-tests.py --explain --run $(if $(BASE),--base $(BASE))

test-core-quick: ## Core: like test-core-affected, without tests marked slow
	$(PYTHON) hack/affected-tests.py --explain --run $(if $(BASE),--base $(BASE)) -- -m "not slow"

test-core-pkg: ## Core: one test folder, e.g. make test-core-pkg PKG=runtime (folders: core/tests/*/)
	@test -n "$(PKG)" && test -d "core/tests/$(PKG)" || { echo "usage: make test-core-pkg PKG=<folder under core/tests>"; exit 2; }
	cd core && uv run pytest -q tests/$(PKG)

test-agent: ## Agent and canary: go test, go vet, golangci-lint
	cd agent && go test ./... && go vet ./...
	@command -v golangci-lint >/dev/null || { echo "golangci-lint not found: run 'make tools'"; exit 1; }
	cd agent && golangci-lint run

test-ui: ## UI: lint, unit tests, build
	cd ui && pnpm install --frozen-lockfile && pnpm lint && pnpm test && pnpm build

test-chart: ## Chart: helm lint, kubeconform, RBAC checks
	bash hack/check-chart.sh

test-testbed: ## Testbed and scenario scripts: syntax, shellcheck, lib.sh unit tests, the judge of fixes (no cluster)
	bash testbed/tests/run.sh
	bash testbed/tests/remediate.sh

test-experiments: ## Experiment harness: gates, normalisation, stats, determinism, generator (core's environment)
	VIRTUAL_ENV= uv run --project core pytest -q experiments/tests

# ---------------------------------------------------------------- testbed and scenarios (sandbox clusters only)
.PHONY: testbed-up testbed-down snapshot scenario
testbed-up: ## Create or reuse the kind cluster for PROFILE (default|calico-rr|calico-rr-v1-23)
	bash testbed/up.sh $(PROFILE)

testbed-down: ## Delete the kind cluster for PROFILE
	bash testbed/down.sh $(PROFILE)

snapshot: ## Take a kubepulse-snapshot/v1 of PROFILE's cluster into OUT (default results/snapshots/...)
	$(PYTHON) testbed/snapshot.py --context $(or $(CONTEXT),kind-kubepulse-$(PROFILE)) \
	  --kind-cluster kubepulse-$(PROFILE) \
	  --out $(or $(OUT),results/snapshots/kubepulse-$(PROFILE)-$(shell date -u +%Y%m%dT%H%M%SZ))

scenario: ## Run a scenario: make scenario S=S1-reddit-rr [ARGS=--control]
	@test -n "$(S)" || { echo "usage: make scenario S=<ID-slug> [ARGS=...]"; exit 2; }
	bash scenarios/run.sh scenarios/$(S) $(ARGS)

# ---------------------------------------------------------------- install (sandbox clusters only)
.PHONY: install uninstall images
install: ## helm upgrade --install on CONTEXT (must be a sandbox context); DASHBOARD_TOKEN=1: token auth with a generated Secret
	bash hack/install.sh install "$(CONTEXT)" $(if $(DASHBOARD_TOKEN),--dashboard-token)

uninstall: ## helm uninstall from CONTEXT (must be a sandbox context)
	bash hack/install.sh uninstall "$(CONTEXT)"

images: ## Build core, agent and canary images; load them into kind CONTEXT (BUILD_ONLY=1: build only)
	bash hack/images.sh $(if $(BUILD_ONLY),--build-only) $(CONTEXT)

# ---------------------------------------------------------------- knowledge base and experiments
.PHONY: kb-validate e1 e2 e3 e4 overhead summary
kb-validate: ## Validate KB entries: schema, consistency, and positive/negative fixtures through the analyzer
	cd core && uv run kubepulse kb validate ../kb

e1: ## E1 (RQ1): dev run on synthetic inputs; FINAL=1 runs the gates, then the pre-registered inputs
	bash hack/tools.sh baselines
	VIRTUAL_ENV= uv run --project core python -m experiments.e1.run $(if $(FINAL),--final,--dev)

e2: ## E2 (RQ2): print the schedule; SLOT=n runs the gates, then that slot (creates and deletes kind clusters, ~14 h)
	VIRTUAL_ENV= uv run --project core python -m experiments.e2.run $(if $(SLOT),--final --slot $(SLOT),--plan)

summary: ## Rebuild results/summary/ from the latest --final run of each experiment
	VIRTUAL_ENV= uv run --project core python -m experiments.summarize

e3: ## E3 (RQ3): print the plan with hours and money; GATES=1 checks whether the evaluation may start (experiments/e3/README.md)
	VIRTUAL_ENV= uv run --project core python -m experiments.e3.run $(if $(GATES),--check-gates,--plan)

e4 overhead: ## Experiments (Phases 2-3)
	@echo "$@: not available yet (see docs/roadmap.md)"; exit 2

# ---------------------------------------------------------------- paper (scse-paper skill)
.PHONY: paper paper-submit paper-short paper-short-submit paper-short-named
paper: ## Build the anonymous paper draft (paper/build/main.pdf); latexmk, or TeX Live through Docker
	bash hack/paper.sh draft

paper-submit: ## Submission build: fails on placeholders, >6 pages, undefined refs, overfull boxes, UNVERIFIED refs
	bash hack/paper.sh submit

paper-short: ## Build the 6-page version (paper/short/build/main.pdf) from the same tables and numbers
	bash hack/paper.sh draft short

paper-short-submit: ## Submission build of the 6-page version, with the same checks as paper-submit
	bash hack/paper.sh submit short

paper-short-named: ## The 6-page version with the author's details, to look at; never submit it for review
	bash hack/paper.sh named short
