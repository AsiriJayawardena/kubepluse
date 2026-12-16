package logtpl

import (
	"container/list"
	"crypto/sha256"
	"encoding/hex"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// Drain constants. They follow the Drain3 defaults (He et al., ICWS 2017).
const (
	paramStr    = "<*>" // the wildcard token of a template
	maxChildren = 100   // children of one tree node, including the wildcard child
	// maxTokens and maxTokenBytes bound the memory of one template.
	maxTokens     = 128
	maxTokenBytes = 128
	// idHexLen is the length of a template id in hex characters.
	idHexLen = 12
)

// level is a log level in the closed set of the metric's label (agent-protocol.md, "Metrics").
type level uint8

const (
	levelError level = iota
	levelWarn
	levelInfo
	levelUnknown
	numLevels
)

var levelNames = [numLevels]string{"error", "warn", "info", "unknown"}

func (l level) String() string { return levelNames[l] }

// cluster is one template: the tokens of the first line that created it, with the positions that
// later lines disagreed on replaced by "<*>".
type cluster struct {
	id        string
	tokens    []string
	text      string
	size      uint64 // lines matched, including the first
	firstSeen time.Time
	created   level // the level of the line that created the template
	levels    [numLevels]uint64
	leaf      *node
	elem      *list.Element
	tree      *tree
}

func (c *cluster) namespace() string { return c.tree.namespace }
func (c *cluster) container() string { return c.tree.container }

// node is a prefix-tree node. The root's children are keyed by token count; below that, by token.
type node struct {
	children map[string]*node
	clusters []*cluster
	parent   *node
	key      string
}

func newNode(parent *node, key string) *node {
	return &node{children: map[string]*node{}, parent: parent, key: key}
}

// budget is the node-wide cap on templates, shared by every tree.
type budget struct {
	total, max int
	// victim returns the tree, other than except, that should give up a template when the node
	// is over its cap, or nil.
	victim func(except *tree) *tree
}

// tree is the Drain parse tree of one (namespace, container).
type tree struct {
	namespace, container string
	maxDepth             int // depth - 2, as in Drain3
	simTh                float64
	maxClusters          int
	budget               *budget

	root *node
	lru  *list.List // of *cluster, most recently used first
	byID map[string]*cluster

	newTotal   uint64 // templates created since the process started
	lastActive time.Time
	dirty      bool
}

func newTree(namespace, container string, depth int, simTh float64, maxClusters int, b *budget) *tree {
	return &tree{
		namespace: namespace, container: container,
		maxDepth: depth - 2, simTh: simTh, maxClusters: maxClusters, budget: b,
		root: newNode(nil, ""), lru: list.New(), byID: map[string]*cluster{},
	}
}

// templateID is the stable id of a template: the hash of its namespace, container and first
// text. The salt resolves the (very unlikely) collision of two templates in one tree.
func templateID(namespace, container, text string, salt int) string {
	h := sha256.New()
	h.Write([]byte(namespace))
	h.Write([]byte{0})
	h.Write([]byte(container))
	h.Write([]byte{0})
	h.Write([]byte(text))
	if salt > 0 {
		h.Write([]byte{0})
		h.Write([]byte(strconv.Itoa(salt)))
	}
	return hex.EncodeToString(h.Sum(nil))[:idHexLen]
}

func hasDigit(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] >= '0' && s[i] <= '9' {
			return true
		}
	}
	return false
}

// tokenize splits a masked message into at most maxTokens tokens of at most maxTokenBytes bytes.
func tokenize(s string) []string {
	toks := strings.Fields(s)
	if len(toks) > maxTokens {
		toks = toks[:maxTokens]
	}
	for i, t := range toks {
		if len(t) > maxTokenBytes {
			toks[i] = truncateUTF8(t, maxTokenBytes)
		}
	}
	return toks
}

// truncateUTF8 cuts s to at most n bytes without splitting a character.
func truncateUTF8(s string, n int) string {
	if len(s) <= n {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}

// search returns the best template for tokens whose similarity reaches simTh, or nil.
func (t *tree) search(tokens []string) *cluster {
	n := len(tokens)
	cur := t.root.children[strconv.Itoa(n)]
	if cur == nil {
		return nil
	}
	depth := 1
	for _, tok := range tokens {
		if depth >= t.maxDepth || depth == n {
			break
		}
		next, ok := cur.children[tok]
		if !ok {
			if next, ok = cur.children[paramStr]; !ok {
				return nil
			}
		}
		cur = next
		depth++
	}
	return t.fastMatch(cur.clusters, tokens)
}

// fastMatch picks the template with the highest similarity, preferring more wildcards on a tie.
func (t *tree) fastMatch(candidates []*cluster, tokens []string) *cluster {
	var best *cluster
	bestSim, bestParams := -1.0, -1
	for _, c := range candidates {
		sim, params := seqDistance(c.tokens, tokens)
		if sim > bestSim || (sim == bestSim && params > bestParams) {
			best, bestSim, bestParams = c, sim, params
		}
	}
	if best != nil && bestSim >= t.simTh {
		return best
	}
	return nil
}

// seqDistance is the share of template tokens equal to the line's, and the template's wildcards.
func seqDistance(template, tokens []string) (float64, int) {
	if len(template) == 0 {
		return 1, 0
	}
	same, params := 0, 0
	for i, tok := range template {
		if tok == paramStr {
			params++
			continue
		}
		if tok == tokens[i] {
			same++
		}
	}
	return float64(same) / float64(len(template)), params
}

// insert places c in the prefix tree (Drain3's add_seq_to_prefix_tree).
func (t *tree) insert(c *cluster) {
	n := len(c.tokens)
	key := strconv.Itoa(n)
	cur := t.root.children[key]
	if cur == nil {
		cur = newNode(t.root, key)
		t.root.children[key] = cur
	}
	depth := 1
	for _, tok := range c.tokens {
		if depth >= t.maxDepth || depth >= n {
			break
		}
		next, ok := cur.children[tok]
		if !ok {
			next = t.newChild(cur, tok)
		}
		cur = next
		depth++
	}
	cur.clusters = append(cur.clusters, c)
	c.leaf = cur
}

// newChild returns the child of cur for a token that has none. Tokens with digits, and tokens
// beyond maxChildren, go to the wildcard child.
func (t *tree) newChild(cur *node, tok string) *node {
	wild, hasWild := cur.children[paramStr]
	if hasDigit(tok) {
		if hasWild {
			return wild
		}
		return t.addChild(cur, paramStr)
	}
	if hasWild {
		if len(cur.children) < maxChildren {
			return t.addChild(cur, tok)
		}
		return wild
	}
	if len(cur.children)+1 < maxChildren {
		return t.addChild(cur, tok)
	}
	return t.addChild(cur, paramStr)
}

func (t *tree) addChild(cur *node, key string) *node {
	n := newNode(cur, key)
	cur.children[key] = n
	return n
}

// add mines one tokenized line. It returns the template and whether the line created it.
func (t *tree) add(tokens []string, now time.Time, lvl level) (*cluster, bool) {
	t.lastActive = now
	t.dirty = true
	if c := t.search(tokens); c != nil {
		changed := false
		for i, tok := range c.tokens {
			if tok != tokens[i] && tok != paramStr {
				c.tokens[i] = paramStr
				changed = true
			}
		}
		if changed {
			c.text = strings.Join(c.tokens, " ")
		}
		c.size++
		t.lru.MoveToFront(c.elem)
		return c, false
	}
	c := &cluster{tokens: tokens, text: strings.Join(tokens, " "), size: 1, firstSeen: now, created: lvl}
	t.attach(c, "")
	t.newTotal++
	return c, true
}

// attach gives c an id (the given one, or one derived from its text), links it into the tree and
// the LRU, and evicts over the caps.
func (t *tree) attach(c *cluster, id string) {
	if id == "" {
		for salt := 0; ; salt++ {
			id = templateID(t.namespace, t.container, c.text, salt)
			if _, taken := t.byID[id]; !taken {
				break
			}
		}
	}
	c.id, c.tree = id, t
	t.byID[id] = c
	t.insert(c)
	c.elem = t.lru.PushFront(c)
	t.budget.total++
	for t.lru.Len() > t.maxClusters {
		t.evict(t.oldest())
	}
	for t.budget.total > t.budget.max {
		if t.lru.Len() > 1 {
			t.evict(t.oldest())
		} else if v := t.budget.victim; v != nil && v(t) != nil {
			o := v(t)
			o.evict(o.oldest())
		} else {
			break
		}
	}
}

// oldest returns the least recently used template. The list holds only *cluster.
func (t *tree) oldest() *cluster {
	c, _ := t.lru.Back().Value.(*cluster)
	return c
}

// evict removes a template and prunes the tree nodes it leaves empty.
func (t *tree) evict(c *cluster) {
	t.lru.Remove(c.elem)
	delete(t.byID, c.id)
	t.budget.total--
	t.dirty = true
	leaf := c.leaf
	for i, x := range leaf.clusters {
		if x == c {
			leaf.clusters = append(leaf.clusters[:i], leaf.clusters[i+1:]...)
			break
		}
	}
	for n := leaf; n.parent != nil && len(n.clusters) == 0 && len(n.children) == 0; n = n.parent {
		delete(n.parent.children, n.key)
	}
}

// clear evicts every template, so the shared budget is released when a tree is dropped.
func (t *tree) clear() {
	for t.lru.Len() > 0 {
		t.evict(t.oldest())
	}
}

// restore adds a template loaded from disk, most recently used last. It is not a new template.
func (t *tree) restore(id string, tokens []string, size uint64, firstSeen time.Time) {
	if len(tokens) == 0 || len(tokens) > maxTokens {
		return
	}
	if _, dup := t.byID[id]; dup {
		return
	}
	c := &cluster{tokens: tokens, text: strings.Join(tokens, " "), size: size, firstSeen: firstSeen, created: levelUnknown}
	t.attach(c, id)
}
