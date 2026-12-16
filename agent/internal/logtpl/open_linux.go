//go:build linux

package logtpl

import (
	"os"
	"syscall"
)

// openNoFollow opens name read-only and fails with ELOOP when its last component is a symlink,
// so a log file swapped for a link to another file is never read.
func openNoFollow(name string) (*os.File, error) {
	return os.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW, 0) //nolint:gosec // G304: name is built from a configured root and names listed with ReadDir
}
