# ADR-0001: Full scope, delivered in phases that each stand alone

- **Status:** accepted, 2026-12-11

## Context

The author decided to implement every part of design v0.1:
- pre-change analysis (RQ1)
- runtime detection (RQ2)
- grounded remediation (RQ3/RQ4)
- the node agent and collection
- the dashboard
- Helm packaging
- the full evaluation (E1–E4)

This holds regardless of any paper schedule. (Amended 2026-12-12: the author owns paper dates; they never set priorities or scope for the build.)

## Decision

- All parts are in scope. No component is parked.
- Delivery follows the design's phase order (0 → 4) in `docs/roadmap.md`. Each phase ends with a standalone, reportable result, so nothing is wasted if a later phase slips.
- Within a phase, components follow the contracts in `docs/specs/`, so parallel work fits together.
- The SCSE paper reports whatever results exist when the author writes it. The complete evaluation goes into a longer paper or a thesis chapter.

## Consequences

- Specs come before code. The amount of moving parts makes interface drift the main risk.
- Experiments keep their integrity rules (frozen KB, control-only fitting, frozen prompts) even under time pressure. These rules are cheap to follow and expensive to recover from if broken.
- The UI and chart are built against the API and config specs, and can start early with mocks.
