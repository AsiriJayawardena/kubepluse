//go:build !linux

package logtpl

import "os"

// openNoFollow opens name read-only. Only Linux nodes run the agent; elsewhere (development) the
// caller's lstat check and the regular-file check in osFS.Open are the protection.
func openNoFollow(name string) (*os.File, error) {
	return os.Open(name) //nolint:gosec // G304: name is built from a configured root and names listed with ReadDir
}
