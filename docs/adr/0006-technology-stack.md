# ADR-0006: Technology stack

- **Status:** accepted, 2026-12-11

| Area | Choice | Why |
|---|---|---|
| Core service and analyzer | Python 3.12, uv, FastAPI, pydantic v2, SQLAlchemy 2 + Alembic, the official `kubernetes` client, httpx | The ML ecosystem (statsmodels, PyOD, Toto, Chronos) sits next to the analyzer; fast iteration for research |
| Findings store | SQLite on a PVC (default); Postgres option | Zero-dependency install on kind; Postgres for shared or large clusters |
| Metrics store | VictoriaMetrics single-node (bundled) or an existing Prometheus | Accepts remote write, speaks PromQL; no TSDB of our own |
| Node agent and canary | Go 1.23+, client-go, distroless static images | Small footprint for overhead claims; native Kubernetes client |
| Collection transport | OpenTelemetry Collector contrib sidecar (pinned) | Persistent queue, hostmetrics, kubeletstats, scraping, all reused |
| Runtime detectors | statsmodels (Holt-Winters), PyOD (Isolation Forest), Toto and Chronos (optional, offline first), plus rules | As in the design; pluggable registry |
| LLM providers | OpenAI-compatible HTTP (Ollama, vLLM, LM Studio, hosted) | One interface for local and hosted; native adapters optional |
| Retrieval | BM25 (`rank-bm25` or similar) over a bundled CHANGELOG index | Small corpus; no vector database needed |
| Validation | kubeconform, server-side dry-run, Kyverno CLI or conftest | Standard tools |
| GitOps PRs | GitHub or GitLab REST via httpx | No heavy SDKs |
| UI | React 18 + TypeScript (strict), Vite, TanStack Query, React Router, IBM Carbon Design System (`@carbon/react`, `@carbon/styles`, `@carbon/colors`, `@carbon/icons-react`, `@carbon/charts-react`), IBM Plex bundled, `openapi-typescript`. Visual design per `docs/specs/ui-design.md` and ADR-0007 | Carbon fits dense operational dashboards (data tables, notifications, charts) and is accessible by default |
| Packaging | Helm 3, CRDs in `crds/`, `values.schema.json` | Matches the design |
| CI | GitHub Actions: lint and test per component, kind smoke install, chart lint and kubeconform | Standard |
| No agent or LLM orchestration framework in the product | n/a | Remediation is one schema-constrained call plus validation; a framework adds weight without benefit |

Pin every dependency version. Record base-image digests in the chart's values.
