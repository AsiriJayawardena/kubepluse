// Package peers will watch the canary pods, split them into the local canary and remote ones,
// and send the remote pod IPs to the local canary with PUT /peers every 30 s and on change. The
// request contract is implemented on the receiving side in package canary
// (docs/specs/agent-protocol.md, "Canary").
//
// Phase 2. This package only fixes the layout.
package peers
