package logtpl

import (
	"errors"
	"io"
	"io/fs"
	"slices"
	"strings"
	"sync"
	"time"
)

// memFS is an in-memory fileSystem with inodes, so tests can rotate, truncate and replace files
// while the miner holds them open, which the real file system does not allow on every platform.
type memFS struct {
	mu       sync.Mutex
	next     int
	files    map[string]*memInode // path -> inode
	symlinks map[string]bool      // paths that are symlinks (to a directory or a file)
}

type memInode struct {
	id   int
	data []byte
}

func newMemFS() *memFS {
	return &memFS{files: map[string]*memInode{}, symlinks: map[string]bool{}}
}

// create makes (or replaces with a new inode) a file holding data.
func (m *memFS) create(path, data string) *memInode {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.next++
	ino := &memInode{id: m.next, data: []byte(data)}
	m.files[path] = ino
	return ino
}

func (m *memFS) append(path, data string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.files[path].data = append(m.files[path].data, data...)
}

func (m *memFS) truncate(path string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.files[path].data = nil
}

// rename moves a file, keeping its inode (as the kubelet's rotation does).
func (m *memFS) rename(from, to string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.files[to] = m.files[from]
	delete(m.files, from)
}

func (m *memFS) remove(path string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	delete(m.files, path)
}

func (m *memFS) symlink(path string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.symlinks[path] = true
}

type memInfo struct {
	name string
	id   int
	size int64
	mode fs.FileMode
}

func (i memInfo) Name() string       { return i.name }
func (i memInfo) Size() int64        { return i.size }
func (i memInfo) Mode() fs.FileMode  { return i.mode }
func (i memInfo) ModTime() time.Time { return time.Time{} }
func (i memInfo) IsDir() bool        { return i.mode.IsDir() }
func (i memInfo) Sys() any           { return i.id }

type memEntry struct{ memInfo }

func (e memEntry) Type() fs.FileMode           { return e.mode.Type() }
func (e memEntry) Info() (fs.FileInfo, error)  { return e.memInfo, nil }

func (m *memFS) ReadDir(dir string) ([]fs.DirEntry, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	prefix := strings.TrimSuffix(dir, "/") + "/"
	seen := map[string]fs.DirEntry{}
	add := func(path string, file bool, ino *memInode) {
		if !strings.HasPrefix(path, prefix) {
			return
		}
		rest := strings.TrimPrefix(path, prefix)
		name, deeper, _ := strings.Cut(rest, "/")
		switch {
		case m.symlinks[prefix+name]:
			seen[name] = memEntry{memInfo{name: name, mode: fs.ModeSymlink | 0o777}}
		case deeper != "" || !file:
			seen[name] = memEntry{memInfo{name: name, mode: fs.ModeDir | 0o755}}
		default:
			seen[name] = memEntry{memInfo{name: name, id: ino.id, size: int64(len(ino.data)), mode: 0o644}}
		}
	}
	for p, ino := range m.files {
		add(p, true, ino)
	}
	for p := range m.symlinks {
		add(p, false, nil)
	}
	if len(seen) == 0 {
		return nil, fs.ErrNotExist
	}
	names := make([]string, 0, len(seen))
	for n := range seen {
		names = append(names, n)
	}
	slices.Sort(names)
	out := make([]fs.DirEntry, len(names))
	for i, n := range names {
		out[i] = seen[n]
	}
	return out, nil
}

func (m *memFS) Lstat(path string) (fs.FileInfo, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if ino, ok := m.files[path]; ok && !m.symlinks[path] {
		return memInfo{name: path, id: ino.id, size: int64(len(ino.data)), mode: 0o644}, nil
	}
	return nil, fs.ErrNotExist
}

func (m *memFS) SameFile(a, b fs.FileInfo) bool {
	ai, aok := a.Sys().(int)
	bi, bok := b.Sys().(int)
	return aok && bok && ai == bi
}

func (m *memFS) Open(path string) (file, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.symlinks[path] {
		return nil, errors.New("refusing to follow a symlink")
	}
	ino, ok := m.files[path]
	if !ok {
		return nil, fs.ErrNotExist
	}
	return &memHandle{fs: m, ino: ino}, nil
}

type memHandle struct {
	fs  *memFS
	ino *memInode
	pos int
}

func (h *memHandle) Read(p []byte) (int, error) {
	h.fs.mu.Lock()
	defer h.fs.mu.Unlock()
	if h.pos >= len(h.ino.data) {
		return 0, io.EOF
	}
	n := copy(p, h.ino.data[h.pos:])
	h.pos += n
	return n, nil
}

func (h *memHandle) Seek(off int64, whence int) (int64, error) {
	h.fs.mu.Lock()
	defer h.fs.mu.Unlock()
	switch whence {
	case io.SeekStart:
		h.pos = int(off)
	case io.SeekEnd:
		h.pos = len(h.ino.data) + int(off)
	default:
		h.pos += int(off)
	}
	return int64(h.pos), nil
}

func (h *memHandle) Close() error { return nil }

func (h *memHandle) Stat() (fs.FileInfo, error) {
	h.fs.mu.Lock()
	defer h.fs.mu.Unlock()
	return memInfo{id: h.ino.id, size: int64(len(h.ino.data)), mode: 0o644}, nil
}
