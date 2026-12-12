// Package facts will collect the node's kubepulse-nodefacts/v1 record (docs/specs/data-formats.md
// §2) from read-only host mounts and Node status.nodeInfo, redact key and token flag values, and
// publish it as the status of the NodeFacts object named after the node, at start, every
// agent.facts.intervalMinutes, and when boot_id or the kubelet version changes
// (docs/specs/crds.md, "NodeFacts").
//
// Phase 2. This package only fixes the layout.
package facts
