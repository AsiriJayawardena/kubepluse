// Package version holds build metadata for the agent and canary binaries.
//
// The release build sets both values with the linker:
//
//	go build -ldflags "-X kubepulse.example.io/agent/internal/version.Version=v0.1.0 \
//	  -X kubepulse.example.io/agent/internal/version.Commit=$(git rev-parse --short HEAD)"
package version

// Version is the semantic version of the build ("0.0.0-dev" for local builds).
var Version = "0.0.0-dev"

// Commit is the source commit of the build ("unknown" for local builds).
var Commit = "unknown"
