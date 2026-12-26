package facts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	sigsyaml "sigs.k8s.io/yaml"
	yamlv2 "sigs.k8s.io/yaml/goyaml.v2"
)

// The collection mirrors testbed/snapshot.py (NodeProbe), which produces the same record from a
// kind node with `docker exec`, so a snapshot's facts do not depend on who collected them.

// Paths are the host files and directories the collector reads. In the agent they are
// read-only hostPath mounts under the host root (docs/specs/agent-protocol.md).
type Paths struct {
	// Cgroup is the cgroup mount point; its file-system type gives the cgroup version.
	Cgroup string
	// KubeletConfig is the kubelet config file (kubeadm: /var/lib/kubelet/config.yaml).
	KubeletConfig string
	// KubeletEnv are environment files whose KUBELET_KUBEADM_ARGS and KUBELET_EXTRA_ARGS hold
	// kubelet flags, read in order.
	KubeletEnv []KubeletEnvFile
	// StaticPods is the static pod manifest directory.
	StaticPods string
	// CNI is the CNI config directory. Only *.conf, *.conflist and *.json names are listed, and
	// only the first of them is read; other files there (calico-kubeconfig holds a token) are
	// never opened.
	CNI string
	// BootID is /proc/sys/kernel/random/boot_id.
	BootID string
	// Modules is /proc/modules. The kernel's module list is global, so the agent reads its own
	// /proc and needs no mount for it.
	Modules string
}

// KubeletEnvFile is a kubelet environment file: the path the collector opens and the file's path
// on the node, which kubelet.flag_files reports.
type KubeletEnvFile struct {
	// Path is where the collector reads the file (under the host root in the agent).
	Path string
	// NodePath is the file's path on the node, without the host root.
	NodePath string
}

// Kubelet environment files on the node, in the order they are read (data-formats §2).
const (
	KubeadmFlagsEnv   = "/var/lib/kubelet/kubeadm-flags.env"
	EtcDefaultKubelet = "/etc/default/kubelet"
)

// HostPaths returns the paths of the agent's mounts under root (KUBEPULSE_HOST_ROOT, "/host" in
// the chart). /proc/modules is read from the container's own /proc.
func HostPaths(root string) Paths {
	j := func(p string) string { return filepath.Join(root, filepath.FromSlash(p)) }
	env := func(p string) KubeletEnvFile { return KubeletEnvFile{Path: j(p), NodePath: p} }
	return Paths{
		Cgroup:        j("/sys/fs/cgroup"),
		KubeletConfig: j("/var/lib/kubelet/config.yaml"),
		KubeletEnv:    []KubeletEnvFile{env(KubeadmFlagsEnv), env(EtcDefaultKubelet)},
		StaticPods:    j("/etc/kubernetes/manifests"),
		CNI:           j("/etc/cni/net.d"),
		BootID:        j("/proc/sys/kernel/random/boot_id"),
		Modules:       "/proc/modules",
	}
}

// Limits that keep a collection small and bounded.
const (
	// DefaultMaxFileBytes caps every file read. A larger file counts as unreadable.
	DefaultMaxFileBytes = 1 << 20
	// maxStaticPodFiles caps the manifests read. More makes static_pods unknown (null).
	maxStaticPodFiles = 64
	// maxKubeletFlagFiles is the CRD's maxItems for status.kubelet.flag_files (crds.md). More
	// assignments make flag_files unknown (null), so the status write is not rejected; kubelet.flags
	// is kept.
	maxKubeletFlagFiles = 16
)

var (
	kubeletEnvVars     = []string{"KUBELET_KUBEADM_ARGS", "KUBELET_EXTRA_ARGS"}
	cniConfigSuffixes  = []string{".conf", ".conflist", ".json"}
	staticPodSuffixes  = []string{".yaml", ".yml", ".json"}
	safeFileNameRE     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)
	envAssignmentRE    = regexp.MustCompile(`^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$`)
	errTooLarge        = errors.New("file exceeds the size cap")
	cgroupVersionByFS  = map[string]string{"cgroup2fs": "v2", "tmpfs": "v1"}
	pythonLineBoundary = strings.NewReplacer(
		"\r\n", "\n", "\r", "\n", "\v", "\n", "\f", "\n", "\x1c", "\n", "\x1d", "\n", "\x1e", "\n",
		"\u0085", "\n", " ", "\n", " ", "\n")
)

// Collector reads a node's facts. The zero value reads nothing from the host; use HostPaths.
type Collector struct {
	Paths Paths
	// ReadKubeletConfig enables the kubelet config file and flags (agent.facts.readKubeletConfig).
	ReadKubeletConfig bool
	// ReadStaticPods enables the static pod manifests (agent.facts.readStaticPods).
	ReadStaticPods bool
	// StatFS returns the file-system type name of a path as `stat -f -c %T` prints it. Defaults
	// to statfs(2) on Linux; elsewhere it fails and the cgroup facts are null.
	StatFS func(path string) (string, error)
	// MaxFileBytes caps file reads; 0 means DefaultMaxFileBytes.
	MaxFileBytes int64
}

// Collect returns the node's redacted record. node supplies status.nodeInfo (kernel, OS image,
// container runtime and kubelet version) and may be nil, which leaves those facts null. notes
// say which facts are unknown and why; they name files, never file content.
func (c *Collector) Collect(nodeName string, node *corev1.Node, now time.Time) (rec Record, notes []string) {
	n := &notesList{}
	rec = Record{
		Format:      Format,
		Node:        nodeName,
		Source:      SourceAgent,
		CollectedAt: ptr(now.UTC().Format("2006-01-02T15:04:05Z")),
		Cgroup:      c.cgroup(n),
		BootID:      c.BootID(),
		CNI:         c.cni(n),
	}
	if node != nil {
		info := node.Status.NodeInfo
		rec.Runtime = parseRuntimeVersion(info.ContainerRuntimeVersion)
		rec.Kernel = nonEmpty(info.KernelVersion)
		rec.OSImage = nonEmpty(info.OSImage)
		rec.Kubelet.Version = nonEmpty(info.KubeletVersion)
	} else {
		n.add("node status unavailable: runtime, kernel, os_image and kubelet.version unknown")
	}
	if c.ReadKubeletConfig {
		rec.Kubelet.Config = c.kubeletConfig(n)
		rec.Kubelet.Flags, rec.Kubelet.FlagFiles = c.kubeletFlags(n)
	}
	if c.ReadStaticPods {
		rec.StaticPods = c.staticPods(n)
	}
	if text, err := c.read(c.Paths.Modules); err == nil {
		rec.KernelModules = parseKernelModules(string(text))
	}
	return redactRecord(rec), n.list
}

// StaticPodStamp fingerprints the static pod manifests by name, size and modification time,
// without reading them, so a per-minute check costs one directory listing and a stat per
// manifest. It is "" when static pods are not read, and "unreadable" when the directory cannot be
// listed. kubeadm rewrites a manifest when it changes a control-plane image.
func (c *Collector) StaticPodStamp() string {
	if !c.ReadStaticPods {
		return ""
	}
	names, err := c.listDir(c.Paths.StaticPods)
	if err != nil {
		return "unreadable"
	}
	var b strings.Builder
	for _, name := range names {
		if !hasSuffix(name, staticPodSuffixes) {
			continue
		}
		fi, err := os.Stat(filepath.Join(c.Paths.StaticPods, name))
		if err != nil {
			fmt.Fprintf(&b, "%s:?\n", name)
			continue
		}
		fmt.Fprintf(&b, "%s:%d:%d\n", name, fi.Size(), fi.ModTime().UnixNano())
	}
	return b.String()
}

// StaticPodImages returns "component=image" for each static pod, sorted; nil when the static
// pods are unknown.
func StaticPodImages(pods []StaticPod) []string {
	if pods == nil {
		return nil
	}
	out := make([]string, 0, len(pods))
	for _, p := range pods {
		out = append(out, deref(p.Component)+"="+deref(p.Image))
	}
	slices.Sort(out)
	return out
}

// BootID returns the host's boot ID, or nil when it cannot be read.
func (c *Collector) BootID() *string {
	b, err := c.read(c.Paths.BootID)
	if err != nil {
		return nil
	}
	return nonEmpty(pyStrip(string(b)))
}

// redactRecord redacts kubelet flags (also in each flag_files item), the kubelet config and
// static pod flags, like the Python reader's NodeFacts.redacted(). It is idempotent.
func redactRecord(r Record) Record {
	r.Kubelet.Flags = redactFlags(r.Kubelet.Flags)
	r.Kubelet.FlagFiles = redactFlagFiles(r.Kubelet.FlagFiles)
	if r.Kubelet.Config != nil {
		r.Kubelet.Config, _ = redactConfig(r.Kubelet.Config).(map[string]any)
	}
	if r.StaticPods != nil {
		pods := make([]StaticPod, len(r.StaticPods))
		for i, p := range r.StaticPods {
			p.Flags = redactFlags(p.Flags)
			pods[i] = p
		}
		r.StaticPods = pods
	}
	return r
}

type notesList struct{ list []string }

func (n *notesList) add(format string, args ...any) {
	n.list = append(n.list, fmt.Sprintf(format, args...))
}

func (c *Collector) cgroup(n *notesList) Cgroup {
	statfs := c.StatFS
	if statfs == nil {
		statfs = statFSType
	}
	fsType, err := statfs(c.Paths.Cgroup)
	if err != nil || fsType == "" {
		n.add("cgroup file-system type unknown")
		return Cgroup{}
	}
	cg := Cgroup{FSType: ptr(fsType)}
	if v, ok := cgroupVersionByFS[fsType]; ok {
		cg.Version = ptr(v)
	}
	return cg
}

func (c *Collector) kubeletConfig(n *notesList) map[string]any {
	b, err := c.read(c.Paths.KubeletConfig)
	if err != nil {
		if !errors.Is(err, fs.ErrNotExist) {
			n.add("kubelet config %s unreadable", filepath.Base(c.Paths.KubeletConfig))
		}
		return nil
	}
	doc, err := loadYAML(b)
	if err != nil {
		n.add("kubelet config %s not parsed", filepath.Base(c.Paths.KubeletConfig))
		return nil
	}
	m, _ := doc.(map[string]any)
	return m
}

// kubeletFlags returns the flags from the kubelet environment files and the assignments they come
// from (kubelet.flag_files), in file order and then line order. The flags are the items' flags
// concatenated. Both are nil when no file is readable, and both are [] when the files read hold
// no assignment. The items are nil (unknown) when they would be incomplete: a file that exists but
// cannot be read, an assignment that does not split, or more than maxKubeletFlagFiles assignments.
func (c *Collector) kubeletFlags(n *notesList) ([]string, []FlagFile) {
	items := []FlagFile{}
	read, complete := false, true
	for _, f := range c.Paths.KubeletEnv {
		b, err := c.read(f.Path)
		if err != nil {
			if !errors.Is(err, fs.ErrNotExist) {
				n.add("%s unreadable; kubelet.flag_files unknown", f.NodePath)
				complete = false
			}
			continue
		}
		read = true
		parsed, ok := parseKubeletEnv(string(b))
		if !ok {
			n.add("%s has an assignment that does not split; kubelet.flag_files unknown", f.NodePath)
			complete = false
		}
		for _, item := range parsed {
			item.File = f.NodePath
			items = append(items, item)
		}
	}
	if !read {
		return nil, nil
	}
	flags := []string{}
	for _, item := range items {
		flags = append(flags, item.Flags...)
	}
	if len(items) > maxKubeletFlagFiles {
		n.add("more than %d kubelet flag assignments; kubelet.flag_files unknown", maxKubeletFlagFiles)
		return flags, nil
	}
	if !complete {
		return flags, nil
	}
	return flags, items
}

// parseKubeletEnv returns one item per KUBELET_KUBEADM_ARGS or KUBELET_EXTRA_ARGS assignment
// (`KUBELET_KUBEADM_ARGS="--a=b --c=d"`), in line order, with File unset. An empty assignment
// gives an item without flags. An assignment that does not split cleanly (such as one continued
// on the next line) is skipped, and the second result is then false. Each assignment's
// flags are normalized on their own, so a flag at the end of one assignment never takes a value
// from the next.
func parseKubeletEnv(text string) ([]FlagFile, bool) {
	items, complete := []FlagFile{}, true
	for _, line := range pySplitLines(text) {
		m := envAssignmentRE.FindStringSubmatch(line)
		if m == nil || !slices.Contains(kubeletEnvVars, m[1]) {
			continue
		}
		// Unquote the assignment's value, then split the result, as the testbed does.
		first, err := shlexSplit(m[2])
		if err != nil {
			complete = false
			continue
		}
		split, err := shlexSplit(strings.Join(first, " "))
		if err != nil {
			complete = false
			continue
		}
		items = append(items, FlagFile{Var: m[1], Flags: startsWithDash(normalizeFlags(split))})
	}
	return items, complete
}

// staticPods returns the static pods sorted by (component, image): [] when the directory is
// absent or holds no manifests, and nil when any manifest cannot be read or parsed, because a
// partial list would hide flags from flag_removed.
func (c *Collector) staticPods(n *notesList) []StaticPod {
	names, err := c.listDir(c.Paths.StaticPods)
	if err != nil {
		n.add("static pod directory unreadable; static_pods unknown")
		return nil
	}
	pods := []StaticPod{}
	count := 0
	for _, name := range names {
		if !hasSuffix(name, staticPodSuffixes) {
			continue
		}
		if count++; count > maxStaticPodFiles {
			n.add("more than %d static pod manifests; static_pods unknown", maxStaticPodFiles)
			return nil
		}
		b, err := c.read(filepath.Join(c.Paths.StaticPods, name))
		if err != nil {
			n.add("static pod %s unreadable; static_pods unknown", name)
			return nil
		}
		doc, err := loadYAML(b)
		if err != nil {
			n.add("static pod %s not parsed; static_pods unknown", name)
			return nil
		}
		pod, ok := parseStaticPod(doc)
		if !ok {
			n.add("static pod %s is not a manifest; static_pods unknown", name)
			return nil
		}
		pods = append(pods, pod)
	}
	slices.SortStableFunc(pods, func(a, b StaticPod) int {
		if c := strings.Compare(deref(a.Component), deref(b.Component)); c != 0 {
			return c
		}
		return strings.Compare(deref(a.Image), deref(b.Image))
	})
	return pods
}

// parseStaticPod returns the component, image and flags of a static pod manifest's first
// container. The component is the first non-empty of labels.component, the container name and
// the pod name (Python truthiness), and null when that value is not a string.
func parseStaticPod(doc any) (StaticPod, bool) {
	m, ok := doc.(map[string]any)
	if !ok {
		return StaticPod{}, false
	}
	metadata := mapping(m["metadata"])
	first := map[string]any{}
	if containers, ok := mapping(m["spec"])["containers"].([]any); ok && len(containers) > 0 {
		first = mapping(containers[0])
	}
	var component any
	for _, candidate := range []any{mapping(metadata["labels"])["component"], first["name"], metadata["name"]} {
		component = candidate
		if truthy(candidate) {
			break
		}
	}
	var tokens []string
	for _, part := range []any{first["command"], first["args"]} {
		if list, ok := part.([]any); ok {
			for _, t := range list {
				if s, ok := t.(string); ok {
					tokens = append(tokens, s)
				}
			}
		}
	}
	pod := StaticPod{Flags: startsWithDash(normalizeFlags(tokens))}
	if s, ok := component.(string); ok {
		pod.Component = &s
	}
	if s, ok := first["image"].(string); ok {
		pod.Image = &s
	}
	return pod, true
}

func (c *Collector) cni(n *notesList) CNI {
	names, err := c.listDir(c.Paths.CNI)
	if err != nil {
		n.add("CNI config directory unreadable")
		return CNI{}
	}
	configs := []string{}
	for _, name := range names {
		if hasSuffix(name, cniConfigSuffixes) {
			configs = append(configs, name)
		}
	}
	out := CNI{ConfigFiles: configs}
	if len(configs) > 0 {
		if b, err := c.read(filepath.Join(c.Paths.CNI, configs[0])); err == nil {
			out.MTU = parseCNIMTU(b)
		}
	}
	return out
}

// parseCNIMTU returns the first positive integer `mtu` in a CNI .conf or .conflist: at the top
// level, then in plugins in order.
func parseCNIMTU(b []byte) *int64 {
	v, err := decodeJSON(b)
	if err != nil {
		return nil
	}
	doc, ok := v.(map[string]any)
	if !ok {
		return nil
	}
	candidates := []map[string]any{doc}
	if plugins, ok := doc["plugins"].([]any); ok {
		for _, p := range plugins {
			if pm, ok := p.(map[string]any); ok {
				candidates = append(candidates, pm)
			}
		}
	}
	for _, cand := range candidates {
		if mtu, ok := cand["mtu"].(int64); ok && mtu > 0 {
			return &mtu
		}
	}
	return nil
}

func parseKernelModules(text string) []string {
	set := map[string]bool{}
	for _, line := range pySplitLines(text) {
		if fields := strings.Fields(line); len(fields) > 0 {
			set[fields[0]] = true
		}
	}
	out := make([]string, 0, len(set))
	for m := range set {
		out = append(out, m)
	}
	slices.Sort(out)
	return out
}

// parseRuntimeVersion splits `containerd://1.7.24` into name and version.
func parseRuntimeVersion(value string) Runtime {
	if value == "" {
		return Runtime{}
	}
	name, version, found := strings.Cut(value, "://")
	if !found {
		return Runtime{Version: ptr(value)}
	}
	return Runtime{Name: nonEmpty(name), Version: nonEmpty(version)}
}

// listDir returns the sorted names in dir that are safe file names; [] when dir does not exist.
func (c *Collector) listDir(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return []string{}, nil
	}
	if err != nil {
		return nil, err
	}
	names := []string{}
	for _, e := range entries {
		if safeFileNameRE.MatchString(e.Name()) {
			names = append(names, e.Name())
		}
	}
	slices.Sort(names)
	return names, nil
}

// read reads a file up to the size cap.
func (c *Collector) read(path string) ([]byte, error) {
	if path == "" {
		return nil, fs.ErrNotExist
	}
	limit := c.MaxFileBytes
	if limit <= 0 {
		limit = DefaultMaxFileBytes
	}
	f, err := os.Open(path) //nolint:gosec // G304: fixed host-mount paths from the agent's configuration, never request input
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }()
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(b)) > limit {
		return nil, errTooLarge
	}
	return b, nil
}

// loadYAML parses one YAML (or JSON) document into JSON value types. Like PyYAML's safe_load,
// an empty input is null and more than one document is an error.
func loadYAML(b []byte) (any, error) {
	dec := yamlv2.NewDecoder(bytes.NewReader(b))
	docs := 0
	for {
		var v any
		err := dec.Decode(&v)
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, err
		}
		if docs++; docs > 1 {
			return nil, errors.New("more than one YAML document")
		}
	}
	if docs == 0 {
		return nil, nil
	}
	j, err := sigsyaml.YAMLToJSON(b)
	if err != nil {
		return nil, err
	}
	return decodeJSON(j)
}

// decodeJSON decodes JSON keeping integers exact (int64) and other numbers as float64.
func decodeJSON(b []byte) (any, error) {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, err
	}
	if dec.More() {
		return nil, errors.New("trailing data after JSON value")
	}
	return numbers(v), nil
}

func numbers(v any) any {
	switch x := v.(type) {
	case map[string]any:
		for k, child := range x {
			x[k] = numbers(child)
		}
		return x
	case []any:
		for i, child := range x {
			x[i] = numbers(child)
		}
		return x
	case json.Number:
		s := x.String()
		if !strings.ContainsAny(s, ".eE") {
			if n, err := strconv.ParseInt(s, 10, 64); err == nil {
				return n
			}
		}
		f, err := x.Float64()
		if err != nil {
			return s
		}
		return f
	default:
		return v
	}
}

// pySplitLines splits like Python's str.splitlines(): on \n, \r\n, \r and the other line
// boundaries Python recognizes, without a trailing empty line.
func pySplitLines(s string) []string {
	if s == "" {
		return nil
	}
	lines := strings.Split(pythonLineBoundary.Replace(s), "\n")
	if lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	return lines
}

// truthy is Python truthiness for JSON values.
func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case int64:
		return x != 0
	case float64:
		return x != 0
	case []any:
		return len(x) > 0
	case map[string]any:
		return len(x) > 0
	default:
		return true
	}
}

func mapping(v any) map[string]any {
	if m, ok := v.(map[string]any); ok {
		return m
	}
	return map[string]any{}
}

func startsWithDash(items []string) []string {
	out := []string{}
	for _, f := range items {
		if strings.HasPrefix(f, "-") {
			out = append(out, f)
		}
	}
	return out
}

func hasSuffix(name string, suffixes []string) bool {
	return slices.ContainsFunc(suffixes, func(s string) bool { return strings.HasSuffix(name, s) })
}

func nonEmpty(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
