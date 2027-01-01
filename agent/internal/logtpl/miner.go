package logtpl

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"k8s.io/utils/clock"
)

// Limits of the miner. They are fixed, not configuration: each bounds memory or CPU, and the
// values are in docs/specs/agent-protocol.md ("Log templates (Drain)").
const (
	// MaxTemplatesTotal caps the live templates over all containers of the node.
	MaxTemplatesTotal = 10000
	// MaxTrees caps the (namespace, container) trees; the least recently active is dropped.
	MaxTrees = 256
	// TreeIdleLimit is how long a tree may sit unused before it and its file are deleted.
	TreeIdleLimit = 7 * 24 * time.Hour

	readChunk        = 64 << 10 // bytes read from one file per round
	maxRounds        = 8        // rounds per poll, so a busy file is read at most 512 KiB per poll
	maxCarry         = 64 << 10 // an incomplete trailing line longer than this is dropped
	maxPartial       = 64 << 10 // the joined message of CRI "P" lines is cut here
	maxMessageBytes  = 4 << 10  // a message is cut here before masking
	drainRounds      = 64       // reads of a rotated-away file after its replacement is seen
	youngFileBytes   = 64 << 10 // a file seen after the first scan below this size is read from its start
	maxRecentCreated = 2000     // templates remembered for newTemplates5m and the report list
	recentWindow     = 5 * time.Minute
)

// Defaults of Config.
const (
	DefaultPollInterval    = time.Second
	DefaultScanInterval    = 5 * time.Second
	DefaultPersistInterval = 5 * time.Minute
)

// Drop reasons of kubepulse_agent_dropped_log_lines_total.
const (
	DropRateCap    = "rate_cap"
	DropParseError = "parse_error"
)

// Config configures a Miner.
type Config struct {
	// NodeName labels the metrics and is masked as a host name.
	NodeName string
	// Roots are the directories that hold <ns>_<pod>_<uid>/<container>/<n>.log, already resolved
	// under the host root.
	Roots []string
	// StateDir is the directory for the persisted trees (the agent passes <state dir>/drain).
	// Empty keeps everything in memory.
	StateDir string

	MaxTemplatesPerContainer int
	SimilarityThreshold      float64
	Depth                    int
	// Redact lists the mask classes (agent.logTemplates.redact).
	Redact []string
	// MaxLinesPerSecond is the per-node cap on mined lines.
	MaxLinesPerSecond int
	// MaxOpenFiles caps the log files tailed at once.
	MaxOpenFiles int

	// PollInterval, ScanInterval and PersistInterval default to 1 s, 5 s and 5 min.
	PollInterval    time.Duration
	ScanInterval    time.Duration
	PersistInterval time.Duration

	// Clock defaults to the real clock.
	Clock clock.WithTicker
	// Logger defaults to slog.Default().
	Logger *slog.Logger
	// OnPoll, when set, runs at the end of every poll. It is a hook for tests.
	OnPoll func()
}

// treeKey identifies a Drain tree.
type treeKey struct{ namespace, container string }

// Miner tails container logs, masks and mines them, and exposes counts and new templates.
type Miner struct {
	cfg    Config
	fsys   fileSystem
	masker *Masker
	clock  clock.WithTicker
	logger *slog.Logger

	droppedRate  atomic.Uint64
	droppedParse atomic.Uint64
	started      atomic.Bool

	// mu guards the fields below, which Families and Summary read from other goroutines.
	mu       sync.Mutex
	trees    map[treeKey]*tree
	budget   budget
	recent   []*cluster // templates created in the last 5 minutes, oldest first
	buckets  []rateBucket
	removed  []string  // state files of dropped trees, deleted at the next save
	restarts []Restart // the newest restart of each container, oldest first

	// Only the Run goroutine touches these.
	tailers      map[string]*tailer
	order        []string
	rot          int
	lim          limiter
	readBuf      []byte
	scanned      bool // the first scan has run
	rootWarned   map[string]bool
	capSkipped   int
	saveWarned   bool
	lastSave     time.Time
	lastScan     time.Time
	loadedStates bool
}

// New returns a Miner. It does not touch the file system until Run.
func New(cfg Config) (*Miner, error) {
	var errs []error
	if len(cfg.Roots) == 0 {
		errs = append(errs, errors.New("no log roots"))
	}
	if cfg.MaxTemplatesPerContainer < 1 {
		errs = append(errs, errors.New("maxTemplatesPerContainer must be at least 1"))
	}
	if cfg.Depth < 3 {
		errs = append(errs, errors.New("depth must be at least 3"))
	}
	if cfg.SimilarityThreshold <= 0 || cfg.SimilarityThreshold > 1 {
		errs = append(errs, errors.New("similarityThreshold must be above 0 and at most 1"))
	}
	if cfg.MaxLinesPerSecond < 1 || cfg.MaxOpenFiles < 1 {
		errs = append(errs, errors.New("maxLinesPerSecond and maxOpenFiles must be at least 1"))
	}
	if err := errors.Join(errs...); err != nil {
		return nil, fmt.Errorf("logtpl: %w", err)
	}
	if cfg.PollInterval <= 0 {
		cfg.PollInterval = DefaultPollInterval
	}
	if cfg.ScanInterval <= 0 {
		cfg.ScanInterval = DefaultScanInterval
	}
	if cfg.PersistInterval <= 0 {
		cfg.PersistInterval = DefaultPersistInterval
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	m := &Miner{
		cfg: cfg, fsys: osFS{}, clock: cfg.Clock, logger: cfg.Logger,
		masker:     NewMasker(cfg.Redact, cfg.NodeName),
		trees:      map[treeKey]*tree{},
		budget:     budget{max: MaxTemplatesTotal},
		tailers:    map[string]*tailer{},
		rootWarned: map[string]bool{},
		lim:        limiter{rate: float64(cfg.MaxLinesPerSecond)},
		readBuf:    make([]byte, readChunk),
	}
	m.budget.victim = m.victimLocked
	for _, class := range []string{classIPs, classHostnames, classUUIDs, classNumbers, classEmails, classTokens} {
		if !slices.Contains(cfg.Redact, class) {
			m.logger.Warn("a log-template mask class is off, so values of that kind can appear in template text", "class", class)
		}
	}
	return m, nil
}

// Run mines until ctx is done. It loads the saved trees, scans for container logs every
// ScanInterval, polls the open files every PollInterval and saves the trees every
// PersistInterval and on exit. After a panic, the caller restarts it; the trees are kept and
// the files are reopened.
func (m *Miner) Run(ctx context.Context) {
	m.closeAll() // files left open by a run that panicked
	defer m.closeAll()
	if !m.loadedStates {
		m.loadedStates = true
		m.loadState()
	}
	defer func() { m.saveState(true) }()
	m.lastSave = m.clock.Now()
	for {
		now := m.clock.Now()
		if !m.scanned || now.Sub(m.lastScan) >= m.cfg.ScanInterval {
			m.scan(now)
			m.lastScan = now
			m.started.Store(true)
		}
		m.poll()
		if now.Sub(m.lastSave) >= m.cfg.PersistInterval {
			m.saveState(false)
			m.lastSave = now
		}
		if m.cfg.OnPoll != nil {
			m.cfg.OnPoll()
		}
		t := m.clock.NewTimer(m.cfg.PollInterval)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
	}
}

// tailer follows the current log file of one container.
type tailer struct {
	namespace, pod, container string
	dir, name                 string
	f                         file
	offset                    int64
	carry                     []byte // an incomplete trailing line
	partial                   []byte // the joined message of CRI "P" lines
	skipToNL                  bool   // discard bytes up to the next newline
	more                      bool   // the last read filled the buffer
	words                     lastWords
}

func (t *tailer) path() string { return t.dir + "/" + t.name }

// podDir splits "<namespace>_<pod>_<uid>". Names that do not have that shape are ignored, which
// also keeps anything unexpected out of metric labels.
func podDir(name string) (namespace, pod string, ok bool) {
	parts := strings.Split(name, "_")
	if len(parts) != 3 || !validName(parts[0], 63, false) || !validName(parts[1], 253, true) || !validUID(parts[2]) {
		return "", "", false
	}
	return parts[0], parts[1], true
}

func validName(s string, limit int, dots bool) bool {
	if s == "" || len(s) > limit {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '-' && (!dots || c != '.') {
			return false
		}
	}
	return true
}

func validUID(s string) bool {
	if s == "" || len(s) > 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if (c < 'a' || c > 'f') && (c < 'A' || c > 'F') && (c < '0' || c > '9') && c != '-' {
			return false
		}
	}
	return true
}

// currentLog returns the highest-numbered "<n>.log" regular file in a container directory.
func (m *Miner) currentLog(dir string) string {
	entries, err := m.fsys.ReadDir(dir)
	if err != nil {
		return ""
	}
	best, bestN := "", -1
	for _, e := range entries {
		name := e.Name()
		if !e.Type().IsRegular() || !strings.HasSuffix(name, ".log") {
			continue
		}
		n, err := strconv.Atoi(strings.TrimSuffix(name, ".log"))
		if err != nil || n < 0 || strconv.Itoa(n) != strings.TrimSuffix(name, ".log") {
			continue
		}
		if n > bestN {
			best, bestN = name, n
		}
	}
	return best
}

// scan lists the roots and starts, switches and stops tailers.
func (m *Miner) scan(now time.Time) {
	seen := map[string]bool{}
	skipped := 0
	for _, root := range m.cfg.Roots {
		podDirs, err := m.fsys.ReadDir(root)
		if err != nil {
			if !m.rootWarned[root] {
				m.rootWarned[root] = true
				m.logger.Warn("log directory is not readable; no logs are mined from it", "dir", root, "err", err)
			}
			continue
		}
		delete(m.rootWarned, root)
		for _, pd := range podDirs {
			if !pd.IsDir() { // a symlink is not a directory here, so it is never followed
				continue
			}
			ns, pod, ok := podDir(pd.Name())
			if !ok {
				continue
			}
			podPath := root + "/" + pd.Name()
			containers, err := m.fsys.ReadDir(podPath)
			if err != nil {
				continue
			}
			for _, cd := range containers {
				if !cd.IsDir() || !validName(cd.Name(), 63, false) {
					continue
				}
				dir := podPath + "/" + cd.Name()
				name := m.currentLog(dir)
				if name == "" {
					continue
				}
				seen[dir] = true
				if !m.track(dir, name, ns, pod, cd.Name(), now) {
					skipped++
				}
			}
		}
	}
	for dir, t := range m.tailers {
		if !seen[dir] {
			m.drain(t, now)
			m.closeTailer(t)
			delete(m.tailers, dir)
		}
	}
	m.order = m.order[:0]
	for dir := range m.tailers {
		m.order = append(m.order, dir)
	}
	slices.Sort(m.order)
	if skipped != m.capSkipped {
		if skipped > 0 {
			m.logger.Warn("more container logs than agent.logTemplates.maxOpenFiles; the rest are not mined",
				"limit", m.cfg.MaxOpenFiles, "skipped", skipped)
		}
		m.capSkipped = skipped
	}
	m.scanned = true
}

// track makes sure a tailer follows dir/name. It returns false when the open-file cap
// stopped it from starting one.
func (m *Miner) track(dir, name, ns, pod, container string, now time.Time) bool {
	t := m.tailers[dir]
	switch {
	case t == nil:
		if len(m.tailers) >= m.cfg.MaxOpenFiles {
			return false
		}
		t = &tailer{namespace: ns, pod: pod, container: container, dir: dir, name: name}
		if !m.openTail(t, !m.scanned) {
			return true
		}
		m.tailers[dir] = t
	case t.name != name: // the container restarted: finish the old file, then read the new one
		m.drain(t, now)
		m.closeTailer(t)
		if laterLog(t.name, name) {
			m.restarted(t, now)
		}
		t.name, t.pod = name, pod
		m.openFrom(t)
	case t.f == nil: // the file vanished and came back
		m.openFrom(t)
	}
	return true
}

// openTail opens a newly seen file. At start-up (first scan) and for files that already hold
// history, it starts at the end; a young file is read from its start.
func (m *Miner) openTail(t *tailer, first bool) bool {
	f, err := m.fsys.Open(t.path())
	if err != nil {
		return false
	}
	fi, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return false
	}
	t.f = f
	if (first || fi.Size() >= youngFileBytes) && !m.seekEnd(t, fi.Size()) {
		m.closeTailer(t)
		return false
	}
	return true
}

// seekEnd positions the tailer at the end of the file. When the last byte is not a newline,
// the line being written is skipped, so a fragment is never mined.
func (m *Miner) seekEnd(t *tailer, size int64) bool {
	t.offset = 0
	if size == 0 {
		return true
	}
	var last [1]byte
	if _, err := t.f.Seek(size-1, io.SeekStart); err == nil {
		n, rerr := t.f.Read(last[:])
		t.skipToNL = rerr == nil && n == 1 && last[0] != '\n'
	}
	if _, err := t.f.Seek(size, io.SeekStart); err != nil {
		return false
	}
	t.offset = size
	return true
}

// openFrom reopens the tailer's file from its start.
func (m *Miner) openFrom(t *tailer) {
	f, err := m.fsys.Open(t.path())
	if err != nil {
		return
	}
	t.f, t.offset, t.carry, t.partial, t.skipToNL = f, 0, nil, nil, false
}

func (m *Miner) closeTailer(t *tailer) {
	if t.f != nil {
		_ = t.f.Close()
		t.f = nil
	}
	t.carry, t.partial, t.skipToNL = nil, nil, false
}

// closeAll closes every file and forgets the tailers, so a restarted Run starts clean.
func (m *Miner) closeAll() {
	for _, t := range m.tailers {
		m.closeTailer(t)
	}
	m.tailers = map[string]*tailer{}
	m.order = m.order[:0]
}

// poll reads every open file in rounds, so a noisy container cannot starve the others.
func (m *Miner) poll() {
	if len(m.order) == 0 {
		return
	}
	start := m.rot % len(m.order)
	m.rot++
	for round := 0; round < maxRounds; round++ {
		now := m.clock.Now()
		more := false
		for i := range m.order {
			t := m.tailers[m.order[(start+i)%len(m.order)]]
			if t == nil || (round > 0 && !t.more) {
				continue
			}
			if m.pollTailer(t, now, round == 0) {
				more = true
			}
		}
		if !more {
			return
		}
	}
}

// pollTailer reads one chunk from t. When check is set it first looks for rotation and
// truncation. It reports whether the file has more data waiting.
func (m *Miner) pollTailer(t *tailer, now time.Time, check bool) bool {
	t.more = false
	if t.f == nil {
		return false
	}
	if check && !m.follow(t, now) {
		return false
	}
	n, err := t.f.Read(m.readBuf)
	if n > 0 {
		t.offset += int64(n)
		m.consume(t, m.readBuf[:n], now)
	}
	if err != nil && !errors.Is(err, io.EOF) {
		m.logger.Debug("log file read failed", "err", err)
		m.closeTailer(t)
		return false
	}
	t.more = n == len(m.readBuf)
	return t.more
}

// follow checks the file's identity and size. It returns false when the tailer was closed.
func (m *Miner) follow(t *tailer, now time.Time) bool {
	cur, err := m.fsys.Lstat(t.path())
	if err != nil { // renamed away or deleted; the open handle may still hold unread lines
		m.drain(t, now)
		m.closeTailer(t)
		return false
	}
	fi, err := t.f.Stat()
	if err != nil {
		m.closeTailer(t)
		return false
	}
	if !m.fsys.SameFile(fi, cur) { // rotated: read the rest of the old file, then the new one
		m.drain(t, now)
		nf, err := m.fsys.Open(t.path())
		if err != nil {
			m.closeTailer(t)
			return false
		}
		_ = t.f.Close()
		t.f, t.offset, t.carry, t.partial, t.skipToNL = nf, 0, nil, nil, false
		return true
	}
	if fi.Size() < t.offset { // truncated in place
		if _, err := t.f.Seek(0, io.SeekStart); err != nil {
			m.closeTailer(t)
			return false
		}
		t.offset, t.carry, t.partial, t.skipToNL = 0, nil, nil, false
	}
	return true
}

// drain reads what is left in the open file, up to drainRounds chunks.
func (m *Miner) drain(t *tailer, now time.Time) {
	if t.f == nil {
		return
	}
	for i := 0; i < drainRounds; i++ {
		n, err := t.f.Read(m.readBuf)
		if n > 0 {
			m.consume(t, m.readBuf[:n], now)
		}
		if err != nil || n == 0 {
			return
		}
	}
}

// consume splits data into lines, keeping an incomplete trailing line for the next read.
func (m *Miner) consume(t *tailer, data []byte, now time.Time) {
	if t.skipToNL {
		i := bytes.IndexByte(data, '\n')
		if i < 0 {
			return
		}
		data, t.skipToNL = data[i+1:], false
	}
	if len(t.carry) > 0 {
		i := bytes.IndexByte(data, '\n')
		if i < 0 {
			if len(t.carry)+len(data) > maxCarry {
				m.droppedParse.Add(1)
				t.carry, t.skipToNL = nil, true
				return
			}
			t.carry = append(t.carry, data...)
			return
		}
		t.carry = append(t.carry, data[:i]...)
		m.handleLine(t, t.carry, now)
		t.carry = t.carry[:0]
		data = data[i+1:]
	}
	for {
		i := bytes.IndexByte(data, '\n')
		if i < 0 {
			break
		}
		m.handleLine(t, data[:i], now)
		data = data[i+1:]
	}
	switch {
	case len(data) > maxCarry:
		m.droppedParse.Add(1)
		t.skipToNL = true
	case len(data) > 0:
		t.carry = append(t.carry[:0], data...)
	default:
		if cap(t.carry) > 4096 {
			t.carry = nil
		}
	}
}

// handleLine parses one CRI line and joins partial lines.
func (m *Miner) handleLine(t *tailer, line []byte, now time.Time) {
	c, err := parseCRI(line)
	if err != nil {
		m.droppedParse.Add(1)
		return
	}
	if room := maxPartial - len(t.partial); room > 0 && (c.partial || len(t.partial) > 0) {
		msg := c.message
		if len(msg) > room {
			msg = msg[:room]
		}
		t.partial = append(t.partial, msg...)
	}
	if c.partial {
		return
	}
	msg := c.message
	if len(t.partial) > 0 {
		msg = t.partial
	}
	m.ingest(t, msg, now)
	if cap(t.partial) > 4096 {
		t.partial = nil
	} else {
		t.partial = t.partial[:0]
	}
}

// ingest rate-limits, masks and mines one complete message.
func (m *Miner) ingest(t *tailer, msg []byte, now time.Time) {
	if len(bytes.TrimSpace(msg)) == 0 {
		return
	}
	if !m.lim.allow(now) {
		m.droppedRate.Add(1)
		return
	}
	s := truncateUTF8(string(msg), maxMessageBytes)
	lvl := detectLevel(s)
	tokens := tokenize(m.masker.Mask(s))
	if len(tokens) == 0 {
		return
	}
	t.words.add(indented(msg), m.record(t.namespace, t.container, tokens, lvl, now), lvl)
}

// Mine adds one raw message of a container, as if it had been read from its log. It masks
// first. The tests and the benchmark use it; the tailer calls the same code.
func (m *Miner) Mine(namespace, container, msg string, now time.Time) {
	s := truncateUTF8(msg, maxMessageBytes)
	lvl := detectLevel(s)
	tokens := tokenize(m.masker.Mask(s))
	if len(tokens) > 0 {
		m.record(namespace, container, tokens, lvl, now)
	}
}

// record mines one masked line and returns the text of its template.
func (m *Miner) record(namespace, container string, tokens []string, lvl level, now time.Time) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	tr := m.treeLocked(namespace, container, now)
	c, created := tr.add(tokens, now, lvl)
	c.levels[lvl]++
	if created {
		m.recent = append(m.recent, c)
		if len(m.recent) > maxRecentCreated {
			m.recent = slices.Delete(m.recent, 0, len(m.recent)-maxRecentCreated)
		}
	}
	m.bump(now, lvl)
	return c.text
}

// treeLocked returns the tree of a container, creating it and dropping the least recently
// active tree when there are MaxTrees.
func (m *Miner) treeLocked(namespace, container string, now time.Time) *tree {
	key := treeKey{namespace, container}
	if tr, ok := m.trees[key]; ok {
		return tr
	}
	if len(m.trees) >= MaxTrees {
		var oldest *tree
		for _, tr := range m.trees {
			if oldest == nil || tr.lastActive.Before(oldest.lastActive) {
				oldest = tr
			}
		}
		m.dropTreeLocked(oldest)
	}
	tr := newTree(namespace, container, m.cfg.Depth, m.cfg.SimilarityThreshold, m.cfg.MaxTemplatesPerContainer, &m.budget)
	tr.lastActive = now
	m.trees[key] = tr
	return tr
}

// victimLocked picks the least recently active tree, other than except, that holds a template.
func (m *Miner) victimLocked(except *tree) *tree {
	var best *tree
	for _, tr := range m.trees {
		if tr != except && tr.lru.Len() > 0 && (best == nil || tr.lastActive.Before(best.lastActive)) {
			best = tr
		}
	}
	return best
}

func (m *Miner) dropTreeLocked(tr *tree) {
	tr.clear()
	delete(m.trees, treeKey{tr.namespace, tr.container})
	m.removed = append(m.removed, stateFileName(tr.namespace, tr.container))
}

// limiter is a token bucket: rate lines per second, with a burst of one second.
type limiter struct {
	rate   float64
	tokens float64
	last   time.Time
}

func (l *limiter) allow(now time.Time) bool {
	if l.last.IsZero() {
		l.last, l.tokens = now, l.rate
	}
	if el := now.Sub(l.last).Seconds(); el > 0 {
		l.tokens = min(l.rate, l.tokens+el*l.rate)
		l.last = now
	}
	if l.tokens >= 1 {
		l.tokens--
		return true
	}
	return false
}

// rateBucket counts the lines of one minute and how many were errors.
type rateBucket struct {
	start         time.Time
	total, errors uint64
}

// bump counts one mined line. The caller holds mu.
func (m *Miner) bump(now time.Time, lvl level) {
	minute := now.Truncate(time.Minute)
	if n := len(m.buckets); n == 0 || !m.buckets[n-1].start.Equal(minute) {
		m.buckets = append(m.buckets, rateBucket{start: minute})
		cut := 0
		for cut < len(m.buckets)-1 && !m.buckets[cut].start.After(now.Add(-recentWindow)) {
			cut++
		}
		m.buckets = m.buckets[cut:]
	}
	b := &m.buckets[len(m.buckets)-1]
	b.total++
	if lvl == levelError {
		b.errors++
	}
}
