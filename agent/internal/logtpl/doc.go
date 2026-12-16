// Package logtpl mines log templates from the container logs of a node (docs/specs/agent-protocol.md,
// "Log templates (Drain)").
//
// The pipeline for one line is: tail a CRI-format file under /var/log/pods, join partial lines,
// apply the per-node rate cap, detect the level, mask every value (addresses, ids, credentials),
// and feed the masked tokens to the Drain tree of the line's (namespace, container). Masking
// always runs before Drain, so a template can never contain a value the enabled masks match.
// Only template text, template ids and counts leave this package: raw lines are never stored,
// logged, exported or persisted.
//
// Files:
//
//	cri.go      CRI line parser
//	mask.go     the masker
//	level.go    level detection
//	drain.go    the Drain parse tree, LRU and stable template ids
//	miner.go    directory scan, tailing with rotation and truncation, rate cap, the Run loop
//	persist.go  atomic save and load of the trees under <state dir>/drain
//	summary.go  the NodeReport section and the kubepulse_logtpl_* metrics
//
// The Miner runs as one goroutine (Run); Families and Summary may be called from others.
package logtpl
