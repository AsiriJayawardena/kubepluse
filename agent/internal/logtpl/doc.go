// Package logtpl will tail CRI-format container logs under /var/log/pods, mask them, mine
// templates with one Drain tree per (namespace, container), persist the trees under
// /var/lib/kubepulse/drain/, and count kubepulse_logtpl_* events. Raw log lines never leave the
// node; only masked templates and counts do (docs/specs/agent-protocol.md, "Log templates").
//
// Phase 2. This package only fixes the layout.
package logtpl
