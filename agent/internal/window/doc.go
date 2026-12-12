// Package window will mark upgrade windows: active while the node is cordoned or its kubelet
// version, boot_id or a static-pod image changed in the last 15 minutes, and cleared 10 minutes
// after none of these holds. It exports kubepulse_upgrade_window
// (docs/specs/agent-protocol.md, "Upgrade window marking").
//
// Phase 2. This package only fixes the layout.
package window
