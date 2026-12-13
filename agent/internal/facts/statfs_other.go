//go:build !linux

package facts

import (
	"errors"
	"runtime"
)

// statFSType is unavailable off Linux; the cgroup facts are then null. The agent runs only on
// Linux nodes; this file lets the package build and test elsewhere.
func statFSType(string) (string, error) {
	return "", errors.New("statfs is not supported on " + runtime.GOOS)
}
