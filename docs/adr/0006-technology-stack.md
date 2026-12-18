# ADR-0006: Technology stack

- **Status:** accepted, 2026-12-11

| Area | Choice | Why |
|---|---|---|
| Core service and analyzer | Python 3.12, uv, FastAPI, pydantic v2, SQLAlchemy 2 + Alembic, the official `kubernetes` client, httpx | The ML ecosystem (statsmodels, scikit-learn, Toto, Chronos) sits next to the analyzer; fast iteration for research |
| Findings store | SQLite on a PVC (default); Postgres option | Zero-dependency install on kind; Postgres for shared or large clusters |
| Metrics store | VictoriaMetrics single-node (bundled) or an existing Prometheus | Accepts remote write, speaks PromQL; no TSDB of our own |
| Node agent and canary | Go 1.23+, client-go, distroless static images | Small footprint for overhead claims; native Kubernetes client |
| Collection transport | OpenTelemetry Collector contrib sidecar (pinned) | Persistent queue, hostmetrics, kubeletstats, scraping, all reused |
| Runtime detectors | statsmodels (Holt-Winters), scikit-learn `IsolationForest` (Isolation Forest; amended 2026-12-18, was PyOD), Toto and Chronos (optional, offline first), plus rules | As in the design; pluggable registry |
| LLM providers | OpenAI-compatible HTTP (Ollama, vLLM, LM Studio, hosted) | One interface for local and hosted; native adapters optional |
| Retrieval | BM25 (`rank-bm25` or similar) over a bundled CHANGELOG index | Small corpus; no vector database needed |
| Validation | kubeconform, server-side dry-run, Kyverno CLI or conftest | Standard tools |
| GitOps PRs | GitHub or GitLab REST via httpx | No heavy SDKs |
| UI | React 18 + TypeScript (strict), Vite, TanStack Query, React Router, IBM Carbon Design System (`@carbon/react`, `@carbon/styles`, `@carbon/colors`, `@carbon/icons-react`, `@carbon/charts-react`), IBM Plex bundled, `openapi-typescript`. Visual design per `docs/specs/ui-design.md` and ADR-0007 | Carbon fits dense operational dashboards (data tables, notifications, charts) and is accessible by default |
| Packaging | Helm 3, CRDs in `crds/`, `values.schema.json` | Matches the design |
| CI | GitHub Actions: lint and test per component, kind smoke install, chart lint and kubeconform | Standard |
| No agent or LLM orchestration framework in the product | n/a | Remediation is one schema-constrained call plus validation; a framework adds weight without benefit |

Pin every dependency version. Record base-image digests in the chart's values.

## Amendment 2026-12-18: Isolation Forest and the foundation models

- **scikit-learn instead of PyOD.** PyOD's `IForest` wraps scikit-learn's `IsolationForest`, but PyOD
  3.6.10 also requires numba (with llvmlite) and matplotlib, which core never uses. On Linux the
  scikit-learn path adds about 34 MiB installed (scikit-learn 1.10.0, joblib, cloudpickle,
  threadpoolctl); PyOD would add about 265 MiB more. The `isolation-forest` detector therefore uses
  scikit-learn directly, pinned in core's dependencies, always available.
- **Foundation models as an optional extra.** `chronos-forecasting` and a CPU-only torch (the PyTorch
  CPU index on Linux and Windows) form the `foundation` extra (`uv sync --extra foundation`). The
  default install and image do not include it. Weights are never downloaded at start-up: they are
  fetched by pinned revision with a sha256 check (`kubepulse models fetch`) into the directory
  `modelPath` names. A detector whose libraries or weights are missing is logged once as unavailable
  and skipped.
- **Toto stays out of the lock.** `toto-ts` 0.2.0 hard-pins numpy, pandas, scikit-learn and
  transformers versions older than core's, and its inference path imports gluonts, which needs
  pandas < 3. Its adapter exists but has not run.
- Sources and sizes: `docs/research/foundation-forecasters.md`.
