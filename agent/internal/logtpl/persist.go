package logtpl

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	stateVersion = 1
	// maxStateFileBytes bounds what the agent reads back: 500 templates of 128 long tokens fit
	// well inside it, and a larger file is not one of ours.
	maxStateFileBytes = 8 << 20
	tmpPrefix         = ".tmp-"
)

// stateFile is the persisted form of one Drain tree: the templates and their ids, never any log
// line. Templates are listed from least to most recently used.
type stateFile struct {
	Version    int             `json:"version"`
	Namespace  string          `json:"namespace"`
	Container  string          `json:"container"`
	LastActive time.Time       `json:"lastActive"`
	Templates  []stateTemplate `json:"templates"`
}

type stateTemplate struct {
	ID        string    `json:"id"`
	Tokens    []string  `json:"tokens"`
	Count     uint64    `json:"count"`
	FirstSeen time.Time `json:"firstSeen"`
}

// stateFileName is the file of one tree. It is a hash, so no name from a pod is ever used as a
// path.
func stateFileName(namespace, container string) string {
	sum := sha256.Sum256([]byte(namespace + "/" + container))
	return hex.EncodeToString(sum[:8]) + ".json"
}

func (t *tree) snapshot() stateFile {
	sf := stateFile{Version: stateVersion, Namespace: t.namespace, Container: t.container, LastActive: t.lastActive.UTC()}
	for e := t.lru.Back(); e != nil; e = e.Prev() {
		c, _ := e.Value.(*cluster)
		sf.Templates = append(sf.Templates, stateTemplate{ID: c.id, Tokens: c.tokens, Count: c.size, FirstSeen: c.firstSeen.UTC()})
	}
	return sf
}

// saveState writes the trees that changed since the last save, atomically, and deletes the
// files of trees that were dropped. A failure is logged once and retried at the next save; the
// in-memory trees stay authoritative.
func (m *Miner) saveState(final bool) {
	dir := m.cfg.StateDir
	if dir == "" {
		return
	}
	type job struct {
		key  treeKey
		name string
		data []byte
	}
	var jobs []job
	m.mu.Lock()
	now := m.clock.Now()
	for _, tr := range m.trees {
		if now.Sub(tr.lastActive) > TreeIdleLimit {
			m.dropTreeLocked(tr)
		}
	}
	removals := m.removed
	m.removed = nil
	for key, tr := range m.trees {
		if !tr.dirty {
			continue
		}
		data, err := json.Marshal(tr.snapshot())
		if err != nil {
			continue
		}
		tr.dirty = false
		jobs = append(jobs, job{key, stateFileName(key.namespace, key.container), data})
	}
	m.mu.Unlock()

	for _, name := range removals {
		if err := os.Remove(filepath.Join(dir, name)); err != nil && !errors.Is(err, fs.ErrNotExist) {
			m.logger.Debug("could not delete a Drain state file", "file", name, "err", err)
		}
	}
	if len(jobs) == 0 {
		return
	}
	var failure error
	if err := os.MkdirAll(dir, 0o700); err != nil {
		failure = err
	}
	for _, j := range jobs {
		err := failure
		if err == nil {
			err = writeAtomic(filepath.Join(dir, j.name), j.data)
		}
		if err != nil {
			failure = err
			m.mu.Lock()
			if tr, ok := m.trees[j.key]; ok {
				tr.dirty = true
			}
			m.mu.Unlock()
		}
	}
	switch {
	case failure != nil && !m.saveWarned:
		m.saveWarned = true
		m.logger.Warn("Drain state not saved; template ids will not survive a restart until it is", "dir", dir, "err", failure, "final", final)
	case failure == nil && m.saveWarned:
		m.saveWarned = false
		m.logger.Info("Drain state saved again")
	}
}

// writeAtomic writes data to a temporary file in the same directory, syncs it and renames it
// over path, so a reader (or a crash) sees the old file or the new one, never half of one.
func writeAtomic(path string, data []byte) (err error) {
	f, err := os.CreateTemp(filepath.Dir(path), tmpPrefix+"*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer func() {
		if err != nil {
			_ = os.Remove(tmp)
		}
	}()
	if _, err = f.Write(data); err != nil {
		_ = f.Close()
		return err
	}
	if err = f.Sync(); err != nil {
		_ = f.Close()
		return err
	}
	if err = f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// loadState rebuilds the trees from the saved files. A file that cannot be read, or is not
// ours, is ignored and removed; the restored templates are not counted as new.
func (m *Miner) loadState() {
	dir := m.cfg.StateDir
	if dir == "" {
		return
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		if !errors.Is(err, fs.ErrNotExist) {
			m.logger.Warn("Drain state directory is not readable; starting with no templates", "dir", dir, "err", err)
		}
		return
	}
	now := m.clock.Now()
	loaded, templates := 0, 0
	for _, e := range entries {
		name := e.Name()
		path := filepath.Join(dir, name)
		if strings.HasPrefix(name, tmpPrefix) {
			_ = os.Remove(path)
			continue
		}
		if !e.Type().IsRegular() || !strings.HasSuffix(name, ".json") {
			continue
		}
		sf, err := readStateFile(path)
		if err == nil && (stateFileName(sf.Namespace, sf.Container) != name ||
			!validName(sf.Namespace, 63, false) || !validName(sf.Container, 63, false)) {
			err = errors.New("the file does not belong to the tree it names")
		}
		if err != nil || len(m.trees) >= MaxTrees || now.Sub(sf.LastActive) > TreeIdleLimit {
			if err != nil {
				m.logger.Warn("ignoring an unreadable Drain state file", "file", name, "err", err)
			}
			_ = os.Remove(path)
			continue
		}
		tr := newTree(sf.Namespace, sf.Container, m.cfg.Depth, m.cfg.SimilarityThreshold, m.cfg.MaxTemplatesPerContainer, &m.budget)
		tr.lastActive = sf.LastActive
		for _, st := range sf.Templates {
			if !validTemplate(st) {
				continue
			}
			tr.restore(st.ID, st.Tokens, st.Count, st.FirstSeen)
		}
		tr.dirty = false
		m.trees[treeKey{sf.Namespace, sf.Container}] = tr
		loaded++
		templates += tr.lru.Len()
	}
	if loaded > 0 {
		m.logger.Info("restored Drain state", "trees", loaded, "templates", templates)
	}
}

func readStateFile(path string) (stateFile, error) {
	var sf stateFile
	fi, err := os.Stat(path)
	if err != nil {
		return sf, err
	}
	if fi.Size() > maxStateFileBytes {
		return sf, errors.New("the file is too large")
	}
	data, err := os.ReadFile(path) //nolint:gosec // G304: a file listed in the agent's own state directory
	if err != nil {
		return sf, err
	}
	if err := json.Unmarshal(data, &sf); err != nil {
		return sf, err
	}
	if sf.Version != stateVersion {
		return sf, errors.New("unsupported state version")
	}
	return sf, nil
}

// validTemplate rejects a saved template the miner could not have produced.
func validTemplate(st stateTemplate) bool {
	if len(st.ID) != idHexLen || len(st.Tokens) == 0 || len(st.Tokens) > maxTokens {
		return false
	}
	if _, err := hex.DecodeString(st.ID); err != nil {
		return false
	}
	for _, tok := range st.Tokens {
		if tok == "" || len(tok) > maxTokenBytes {
			return false
		}
	}
	return true
}
