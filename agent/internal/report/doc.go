// Package report will write the NodeReport status (docs/specs/crds.md, "NodeReport") with
// server-side apply and field manager "kubepulse-agent": every agent.reportSeconds, and at once
// when a probe ratio moves by more than 0.2 or the upgrade window changes. Each report carries
// at most 50 new redacted log templates.
//
// Phase 2. This package only fixes the layout.
package report
