//go:build linux

package facts

import (
	"fmt"
	"syscall"
)

// File-system magic numbers (linux/magic.h) and the names `stat -f -c %T` prints for them.
var fsTypeNames = map[int64]string{
	0x63677270: "cgroup2fs",
	0x01021994: "tmpfs",
	0x0027e0eb: "cgroupfs",
}

// statFSType returns the file-system type of path as `stat -f -c %T` names it.
func statFSType(path string) (string, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return "", err
	}
	magic := int64(st.Type) //nolint:unconvert // Statfs_t.Type is int32 on some architectures
	if name, ok := fsTypeNames[magic]; ok {
		return name, nil
	}
	return fmt.Sprintf("UNKNOWN (0x%x)", magic), nil
}
