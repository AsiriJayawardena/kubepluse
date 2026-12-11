# ADR-0007: Name and design language

- **Status:** accepted, 2026-12-11

## Decision

1. **Name.** The product is **KubePulse** (previously the working name Sentinel). Identifiers follow from it:
   - CLI and Python package `kubepulse`
   - chart `charts/kubepulse`
   - namespaces `kubepulse-system` and `kubepulse-agent`
   - metric prefix `kubepulse_`
   - API group `kubepulse.example.io` (a placeholder until a real domain exists)
   - sandbox contexts `kind-kubepulse-*`
   - environment prefix `KUBEPULSE_`
2. **Design language.** The dashboard follows IBM's Carbon Design System (`docs/specs/ui-design.md`):
   - `g100` dark theme by default, with light (`g10`) and system options
   - blue-first colour: blue for actions, data, information and healthy states; warm hues only for attention states; no green
   - notifications without borders, outlines or accent stripes; status shown by icon shape, label and colour
   - IBM Plex fonts bundled locally
   - no IBM branding: KubePulse is not an IBM product

## Name check (11 Dec 2026)

"KubePulse" is already used in the Kubernetes space:
- a commercial-looking "Kubernetes Fleet Intelligence" platform (kubepulse.pages.dev) that installs with `helm install kubepulse kubepulse/kubepulse`
- a cluster test application on GitHub (CmdrSharp/kubepulse) with its own Helm repository
- a monitoring dashboard image on Docker Hub (dhruvmistry200/kubepulse-dashboard)

The paper is double-blind, so the name doesn't affect review. Before any public release (repository, chart repository, images), either confirm the name is clear or change it. A change is a text replacement across the repository, because every identifier derives from the single name above.

## Consequences

- Specs, skills, CRDs, chart values and metric names use the new identifiers. Code reused from the earlier `sentinel-agent-kit.zip` must be renamed when it is brought in (see `docs/specs/cluster-guard.md`).
- UI work is checked against `docs/specs/ui-design.md`: lint rules, a contrast test, a computed-style test for notification borders, and screenshots in both themes.
