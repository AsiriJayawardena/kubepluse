package logtpl

import (
	"errors"
	"io"
	"io/fs"
	"os"
)

// fileSystem is the part of the file system the tailer uses. Tests replace it with an in-memory
// one that can rotate files, which the real one cannot do portably.
type fileSystem interface {
	// ReadDir lists a directory. Entries are classified without following symlinks.
	ReadDir(name string) ([]fs.DirEntry, error)
	// Lstat describes name without following a symlink.
	Lstat(name string) (fs.FileInfo, error)
	// Open opens a regular file for reading and refuses a symlink.
	Open(name string) (file, error)
	// SameFile reports whether two infos describe the same file (the same inode).
	SameFile(a, b fs.FileInfo) bool
}

// file is an open log file.
type file interface {
	io.ReadSeeker
	io.Closer
	Stat() (fs.FileInfo, error)
}

// errNotRegular is returned when a log path is not a regular file.
var errNotRegular = errors.New("not a regular file")

type osFS struct{}

func (osFS) ReadDir(name string) ([]fs.DirEntry, error) { return os.ReadDir(name) }
func (osFS) Lstat(name string) (fs.FileInfo, error)     { return os.Lstat(name) }
func (osFS) SameFile(a, b fs.FileInfo) bool             { return os.SameFile(a, b) }

func (osFS) Open(name string) (file, error) {
	f, err := openNoFollow(name)
	if err != nil {
		return nil, err
	}
	fi, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, err
	}
	if !fi.Mode().IsRegular() {
		_ = f.Close()
		return nil, errNotRegular
	}
	return f, nil
}
