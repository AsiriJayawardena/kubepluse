// Package probes will probe remote canary pod IPs from the host network (GET /ok, and GET /large
// for the MTU check), resolve DNS through the cluster DNS Service, and scrape the local canary's
// /metrics over the node-local veth, re-exporting it with source="canary"
// (docs/specs/agent-protocol.md, "Canary" and "Metrics").
//
// Phase 2. This package only fixes the layout.
package probes
