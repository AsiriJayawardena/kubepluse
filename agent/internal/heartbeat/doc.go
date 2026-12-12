// Package heartbeat will renew the Lease kubepulse-agent-<node> in the agent's namespace every
// agent.heartbeatSeconds, using its own client and rate limiter. It never waits on another
// sub-system; on failure it retries with backoff and counts
// kubepulse_agent_heartbeat_failures_total. Core marks a node silent when the Lease is older
// than three intervals (docs/specs/crds.md, "NodeReport"; ADR-0004).
//
// Phase 2. This package only fixes the layout.
package heartbeat
