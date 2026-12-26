package facts

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
)

// checkFlagFiles asserts the kubelet.flag_files contract (data-formats §2): flag_files is null
// whenever kubelet.flags is; otherwise kubelet.flags is the items' flags concatenated in order,
// every item has non-null flags, and every file is a node path (never under the host root).
func checkFlagFiles(t *testing.T, k Kubelet) {
	t.Helper()
	if k.Flags == nil {
		if k.FlagFiles != nil {
			t.Errorf("flag_files = %+v while kubelet.flags is null", k.FlagFiles)
		}
		return
	}
	if k.FlagFiles == nil {
		return // unknown provenance (too many assignments)
	}
	concat := []string{}
	for _, item := range k.FlagFiles {
		if item.Flags == nil {
			t.Errorf("flag_files item %+v has null flags", item)
		}
		if item.File != KubeadmFlagsEnv && item.File != EtcDefaultKubelet {
			t.Errorf("flag_files item file = %q, want the node path", item.File)
		}
		concat = append(concat, item.Flags...)
	}
	if !slices.Equal(concat, k.Flags) {
		t.Errorf("kubelet.flags = %q, but the flag_files items concatenate to %q", k.Flags, concat)
	}
}

// envCollector returns a collector over a temporary host root that holds only the given files
// (node path -> content).
func envCollector(t *testing.T, files map[string]string) *Collector {
	t.Helper()
	root := t.TempDir()
	for p, content := range files {
		full := filepath.Join(root, filepath.FromSlash(p))
		if err := os.MkdirAll(filepath.Dir(full), 0o750); err != nil {
			t.Fatalf("mkdir: %v", err)
		}
		if err := os.WriteFile(full, []byte(content), 0o600); err != nil {
			t.Fatalf("write %s: %v", p, err)
		}
	}
	paths := HostPaths(root)
	paths.Modules = filepath.Join(root, "proc", "modules")
	return &Collector{
		Paths:             paths,
		ReadKubeletConfig: true,
		StatFS:            func(string) (string, error) { return "", errors.New("no statfs in tests") },
	}
}

func item(file, variable string, flags ...string) FlagFile {
	if flags == nil {
		flags = []string{}
	}
	return FlagFile{File: file, Var: variable, Flags: flags}
}

func TestKubeletFlagFiles(t *testing.T) {
	tests := []struct {
		name      string
		files     map[string]string
		wantFlags []string
		wantItems []FlagFile
	}{
		{
			name: "both files, in file order",
			files: map[string]string{
				KubeadmFlagsEnv:   `KUBELET_KUBEADM_ARGS="--node-ip=10.0.0.5 --pod-infra-container-image=registry.k8s.io/pause:3.10"` + "\n",
				EtcDefaultKubelet: "KUBELET_EXTRA_ARGS=--v=2\n",
			},
			wantFlags: []string{"--node-ip=10.0.0.5", "--pod-infra-container-image=registry.k8s.io/pause:3.10", "--v=2"},
			wantItems: []FlagFile{
				item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--node-ip=10.0.0.5", "--pod-infra-container-image=registry.k8s.io/pause:3.10"),
				item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS", "--v=2"),
			},
		},
		{
			name:      "only kubeadm-flags.env",
			files:     map[string]string{KubeadmFlagsEnv: `KUBELET_KUBEADM_ARGS="--a=1"`},
			wantFlags: []string{"--a=1"},
			wantItems: []FlagFile{item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--a=1")},
		},
		{
			name:      "only /etc/default/kubelet",
			files:     map[string]string{EtcDefaultKubelet: `KUBELET_EXTRA_ARGS="--pod-infra-container-image=registry.k8s.io/pause:3.10"`},
			wantFlags: []string{"--pod-infra-container-image=registry.k8s.io/pause:3.10"},
			wantItems: []FlagFile{item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS", "--pod-infra-container-image=registry.k8s.io/pause:3.10")},
		},
		{
			name:      "neither file: unknown",
			files:     map[string]string{},
			wantFlags: nil,
			wantItems: nil,
		},
		{
			name: "files without an assignment: known empty",
			files: map[string]string{
				KubeadmFlagsEnv:   "# nothing here\nOTHER=\"--x=1\"\nKUBELET_KUBEADM_ARGS_OLD=\"--y=2\"\n",
				EtcDefaultKubelet: "",
			},
			wantFlags: []string{},
			wantItems: []FlagFile{},
		},
		{
			name: "empty assignments give items without flags",
			files: map[string]string{
				KubeadmFlagsEnv:   `KUBELET_KUBEADM_ARGS=""`,
				EtcDefaultKubelet: "KUBELET_EXTRA_ARGS=\n",
			},
			wantFlags: []string{},
			wantItems: []FlagFile{item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS"), item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS")},
		},
		{
			// The value is unquoted, joined and split again, as the testbed does: `--d=one\ two`
			// becomes `--d=one` and a bare `two`, which is dropped.
			name: "quoting: double, single, nested, escapes and export",
			files: map[string]string{
				KubeadmFlagsEnv:   `KUBELET_KUBEADM_ARGS="--b='two words' --c --node-labels=a=b,c=d"`,
				EtcDefaultKubelet: `export KUBELET_EXTRA_ARGS='--labels="x y" --v=2' ` + "\n" + `KUBELET_EXTRA_ARGS=--d=one\ two`,
			},
			wantFlags: []string{"--b=two words", "--c", "--node-labels=a=b,c=d", "--labels=x y", "--v=2", "--d=one"},
			wantItems: []FlagFile{
				item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--b=two words", "--c", "--node-labels=a=b,c=d"),
				item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS", "--labels=x y", "--v=2"),
				item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS", "--d=one"),
			},
		},
		{
			name: "two assignments in one file, in line order",
			files: map[string]string{
				KubeadmFlagsEnv: "KUBELET_EXTRA_ARGS=\"--b=2\"\nKUBELET_KUBEADM_ARGS=\"--a=1\"\nKUBELET_KUBEADM_ARGS=\"--a=3\"\n",
			},
			wantFlags: []string{"--b=2", "--a=1", "--a=3"},
			wantItems: []FlagFile{
				item(KubeadmFlagsEnv, "KUBELET_EXTRA_ARGS", "--b=2"),
				item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--a=1"),
				item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--a=3"),
			},
		},
		{
			// The flags that were read stay, but where every flag is set is unknown.
			name: "an assignment that does not split leaves the items unknown",
			files: map[string]string{
				KubeadmFlagsEnv:   `KUBELET_KUBEADM_ARGS="--a=1"`,
				EtcDefaultKubelet: "KUBELET_EXTRA_ARGS=\"--v=2 \\\n  --a=3\"\n",
			},
			wantFlags: []string{"--a=1"},
			wantItems: nil,
		},
		{
			name: "normalization stays inside one assignment",
			files: map[string]string{
				KubeadmFlagsEnv: "KUBELET_KUBEADM_ARGS=\"--a\"\r\nKUBELET_EXTRA_ARGS=\"b --c d\"\r\n",
			},
			wantFlags: []string{"--a", "--c=d"},
			wantItems: []FlagFile{
				item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--a"),
				item(KubeadmFlagsEnv, "KUBELET_EXTRA_ARGS", "--c=d"),
			},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			c := envCollector(t, tc.files)
			rec, _ := c.Collect("n", nil, collectedAt)
			if !reflect.DeepEqual(rec.Kubelet.Flags, tc.wantFlags) {
				t.Errorf("kubelet.flags = %#v, want %#v", rec.Kubelet.Flags, tc.wantFlags)
			}
			if !reflect.DeepEqual(rec.Kubelet.FlagFiles, tc.wantItems) {
				t.Errorf("kubelet.flag_files = %#v, want %#v", rec.Kubelet.FlagFiles, tc.wantItems)
			}
			if tc.wantItems != nil || tc.wantFlags == nil {
				checkFlagFiles(t, rec.Kubelet)
			}
		})
	}
}

// A file that exists but cannot be read (here a directory in its place) is not the same as an
// absent one: its flags are missing from kubelet.flags, so the items are unknown and noted.
func TestKubeletFlagFilesUnreadableFile(t *testing.T) {
	c := envCollector(t, map[string]string{
		KubeadmFlagsEnv:                    `KUBELET_KUBEADM_ARGS="--a=1"`,
		EtcDefaultKubelet + "/placeholder": "",
	})
	rec, notes := c.Collect("n", nil, collectedAt)
	if !reflect.DeepEqual(rec.Kubelet.Flags, []string{"--a=1"}) || rec.Kubelet.FlagFiles != nil {
		t.Errorf("kubelet = %+v, want the readable file's flags and null flag_files", rec.Kubelet)
	}
	if !slices.ContainsFunc(notes, func(s string) bool { return strings.Contains(s, EtcDefaultKubelet+" unreadable") }) {
		t.Errorf("notes = %q, want one naming the unreadable file", notes)
	}
}

// The JSON names and the null/[] distinction: the record form has "flag_files": null when unknown;
// the published status omits it then, and keeps [] and an empty item's "flags": [].
func TestKubeletFlagFilesJSON(t *testing.T) {
	c := envCollector(t, map[string]string{EtcDefaultKubelet: "KUBELET_EXTRA_ARGS=\nKUBELET_EXTRA_ARGS=--v=2\n"})
	rec, _ := c.Collect("n", nil, collectedAt)
	status, err := rec.Status()
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	got, _, _ := unstructured.NestedSlice(status, "kubelet", "flag_files")
	want := []any{
		map[string]any{"file": EtcDefaultKubelet, "var": "KUBELET_EXTRA_ARGS", "flags": []any{}},
		map[string]any{"file": EtcDefaultKubelet, "var": "KUBELET_EXTRA_ARGS", "flags": []any{"--v=2"}},
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("status.kubelet.flag_files = %#v, want %#v", got, want)
	}

	empty := envCollector(t, map[string]string{KubeadmFlagsEnv: "# no assignment\n"})
	rec, _ = empty.Collect("n", nil, collectedAt)
	if status, err = rec.Status(); err != nil {
		t.Fatalf("status: %v", err)
	}
	if got, found, _ := unstructured.NestedSlice(status, "kubelet", "flag_files"); !found || len(got) != 0 {
		t.Errorf("status.kubelet.flag_files = %v (found %v), want []", got, found)
	}

	none := envCollector(t, map[string]string{})
	rec, _ = none.Collect("n", nil, collectedAt)
	if b := marshal(t, rec); !strings.Contains(string(b), `"flag_files": null`) {
		t.Errorf("record without kubelet env files lacks \"flag_files\": null:\n%s", b)
	}
	if status, err = rec.Status(); err != nil {
		t.Fatalf("status: %v", err)
	}
	if _, found, _ := unstructured.NestedFieldNoCopy(status, "kubelet", "flag_files"); found {
		t.Error("status carries a null flag_files; null fields are omitted")
	}
}

// agent.facts.readKubeletConfig: false (KUBEPULSE_FACTS_READ_KUBELET_CONFIG) makes kubelet.config,
// kubelet.flags and kubelet.flag_files null, even with both files present.
func TestKubeletFlagFilesNotRead(t *testing.T) {
	c := envCollector(t, map[string]string{
		KubeadmFlagsEnv:   `KUBELET_KUBEADM_ARGS="--a=1"`,
		EtcDefaultKubelet: `KUBELET_EXTRA_ARGS="--b=2"`,
	})
	c.ReadKubeletConfig = false
	rec, _ := c.Collect("n", nil, collectedAt)
	if rec.Kubelet.Config != nil || rec.Kubelet.Flags != nil || rec.Kubelet.FlagFiles != nil {
		t.Errorf("kubelet = %+v, want null config, flags and flag_files", rec.Kubelet)
	}
	status, err := rec.Status()
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	for _, field := range []string{"config", "flags", "flag_files"} {
		if _, found, _ := unstructured.NestedFieldNoCopy(status, "kubelet", field); found {
			t.Errorf("status.kubelet.%s present with readKubeletConfig false", field)
		}
	}
}

// Sensitive values are redacted inside flag_files exactly as in kubelet.flags: by flag name
// (both the = and the two-item form) and by value (key paths, JWT-like tokens).
func TestKubeletFlagFilesRedacted(t *testing.T) {
	const jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJGSVhUVVJFLVNFQ1JFVCJ9.c2lnbmF0dXJl"
	c := envCollector(t, map[string]string{
		KubeadmFlagsEnv: `KUBELET_KUBEADM_ARGS="--bootstrap-token FIXTURE-SECRET-1 --kubeconfig=/etc/kubernetes/kubelet.conf --v=2"`,
		EtcDefaultKubelet: `KUBELET_EXTRA_ARGS="--registry-password=FIXTURE-SECRET-2 --tls-private-key-file /var/lib/kubelet/pki/kubelet.key ` +
			`--node-labels=team=a --provider-id=` + jwt + `"`,
	})
	rec, _ := c.Collect("n", nil, collectedAt)
	want := []FlagFile{
		item(KubeadmFlagsEnv, "KUBELET_KUBEADM_ARGS", "--bootstrap-token="+Redacted, "--kubeconfig="+Redacted, "--v=2"),
		item(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS",
			"--registry-password="+Redacted, "--tls-private-key-file="+Redacted, "--node-labels=team=a", "--provider-id="+Redacted),
	}
	if !reflect.DeepEqual(rec.Kubelet.FlagFiles, want) {
		t.Errorf("kubelet.flag_files = %#v, want %#v", rec.Kubelet.FlagFiles, want)
	}
	checkFlagFiles(t, rec.Kubelet)
	b := marshal(t, rec)
	for _, leak := range []string{"FIXTURE-SECRET", "kubelet.key", "kubelet.conf", jwt[:20]} {
		if strings.Contains(string(b), leak) {
			t.Errorf("%q survived redaction:\n%s", leak, b)
		}
	}
}

// redactRecord redacts the items like kubelet.flags (redact_flag_files in core): as one list cut
// back at the item boundaries, so the two-item form is redacted within an item and across two,
// and the items stay equal to the redacted kubelet.flags. Items' flags stay non-null, and
// redaction is idempotent.
func TestRedactRecordFlagFiles(t *testing.T) {
	items := []FlagFile{
		{File: KubeadmFlagsEnv, Var: "KUBELET_KUBEADM_ARGS", Flags: []string{"--token", "FIXTURE-SECRET-1", "--password"}},
		{File: EtcDefaultKubelet, Var: "KUBELET_EXTRA_ARGS", Flags: []string{"FIXTURE-SECRET-2", "--v=2", "--client-key=/etc/x.key"}},
		{File: EtcDefaultKubelet, Var: "KUBELET_EXTRA_ARGS", Flags: nil},
	}
	var flags []string
	for _, item := range items {
		flags = append(flags, item.Flags...)
	}
	rec := Record{Kubelet: Kubelet{Flags: flags, FlagFiles: items}}
	got := redactRecord(rec)
	want := []FlagFile{
		{File: KubeadmFlagsEnv, Var: "KUBELET_KUBEADM_ARGS", Flags: []string{"--token", Redacted, "--password"}},
		{File: EtcDefaultKubelet, Var: "KUBELET_EXTRA_ARGS", Flags: []string{Redacted, "--v=2", "--client-key=" + Redacted}},
		{File: EtcDefaultKubelet, Var: "KUBELET_EXTRA_ARGS", Flags: []string{}},
	}
	if !reflect.DeepEqual(got.Kubelet.FlagFiles, want) {
		t.Errorf("redacted flag_files = %#v, want %#v", got.Kubelet.FlagFiles, want)
	}
	checkFlagFiles(t, got.Kubelet)
	if rec.Kubelet.FlagFiles[0].Flags[1] != "FIXTURE-SECRET-1" {
		t.Error("redactRecord changed its input")
	}
	if again := redactRecord(got); !reflect.DeepEqual(again, got) {
		t.Errorf("redactRecord is not idempotent: %#v", again.Kubelet.FlagFiles)
	}
	// An item's flags have no spare capacity, so appending to them never overwrites the next item's.
	if first := got.Kubelet.FlagFiles[0].Flags; cap(first) != len(first) {
		t.Errorf("item flags have capacity %d for %d flags", cap(first), len(first))
	}
	if redactRecord(Record{}).Kubelet.FlagFiles != nil {
		t.Error("null flag_files must stay null")
	}
	if got := redactFlagFiles([]FlagFile{{Var: "KUBELET_EXTRA_ARGS"}}); got[0].Flags == nil {
		t.Error("an item without flags must get [] (the CRD requires flags)")
	}
}

// More assignments than the CRD's maxItems make flag_files unknown, so the status write is not
// rejected; kubelet.flags is kept.
func TestKubeletFlagFilesTooMany(t *testing.T) {
	var b strings.Builder
	var wantFlags []string
	for i := range maxKubeletFlagFiles + 1 {
		fmt.Fprintf(&b, "KUBELET_EXTRA_ARGS=--f%d=1\n", i)
		wantFlags = append(wantFlags, fmt.Sprintf("--f%d=1", i))
	}
	c := envCollector(t, map[string]string{EtcDefaultKubelet: b.String()})
	rec, notes := c.Collect("n", nil, collectedAt)
	if rec.Kubelet.FlagFiles != nil {
		t.Errorf("flag_files has %d items, want null above %d", len(rec.Kubelet.FlagFiles), maxKubeletFlagFiles)
	}
	if !slices.Equal(rec.Kubelet.Flags, wantFlags) {
		t.Errorf("kubelet.flags = %q, want %q", rec.Kubelet.Flags, wantFlags)
	}
	if !slices.ContainsFunc(notes, func(n string) bool { return strings.Contains(n, "flag_files unknown") }) {
		t.Errorf("notes = %q, want one about flag_files", notes)
	}

	// Exactly the maximum is kept.
	c = envCollector(t, map[string]string{EtcDefaultKubelet: strings.Repeat("KUBELET_EXTRA_ARGS=--v=2\n", maxKubeletFlagFiles)})
	if rec, _ = c.Collect("n", nil, collectedAt); len(rec.Kubelet.FlagFiles) != maxKubeletFlagFiles {
		t.Errorf("flag_files = %d items, want %d", len(rec.Kubelet.FlagFiles), maxKubeletFlagFiles)
	}
}

// A flag that moves from kubeadm-flags.env to /etc/default/kubelet leaves kubelet.flags as it was
// but changes flag_files, which is content: the next full collection writes it.
func TestPublisherWritesWhenOnlyFlagFilesChange(t *testing.T) {
	root := copyTree(t, filepath.Join("testdata", "rootfs", "cp-v2"))
	write := func(p, content string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(root, filepath.FromSlash(p)), []byte(content), 0o600); err != nil {
			t.Fatalf("write %s: %v", p, err)
		}
	}
	write(KubeadmFlagsEnv, `KUBELET_KUBEADM_ARGS="--node-ip=172.18.0.3 --pod-infra-container-image=registry.k8s.io/pause:3.10"`+"\n")
	write(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS=\"--v=2\"\n")
	collector := fixture("cp-v2", "cgroup2fs")
	collector.Paths = HostPaths(root)
	collector.Paths.Modules = filepath.Join(root, "proc", "modules")

	clock := testingclock.NewFakeClock(collectedAt)
	nodes := kube.NodeGetterFunc(func(context.Context) (*corev1.Node, error) {
		return nodeWith("kp-control-plane", "containerd://2.1.4"), nil
	})
	dyn := kubetest.NewDynamic()
	pub := NewPublisher(PublisherConfig{
		Collector: collector, Nodes: nodes, NodeName: "kp-control-plane", Interval: 10 * time.Minute,
		Writer: kube.NewStatusWriter(dyn, kube.NodeFactsResource, "NodeFacts", "kp-control-plane", nil, nodes),
		Clock:  clock, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	ctx := context.Background()
	if err := pub.tick(ctx); err != nil {
		t.Fatalf("first tick: %v", err)
	}
	flagsBefore := publishedKubelet(t, dyn, "flags")

	write(KubeadmFlagsEnv, `KUBELET_KUBEADM_ARGS="--node-ip=172.18.0.3"`+"\n")
	write(EtcDefaultKubelet, "KUBELET_EXTRA_ARGS=\"--pod-infra-container-image=registry.k8s.io/pause:3.10 --v=2\"\n")
	dyn.ClearActions()
	clock.Step(10 * time.Minute)
	if err := pub.tick(ctx); err != nil {
		t.Fatalf("interval tick: %v", err)
	}
	if got, want := kubetest.Actions(&dyn.Fake), []string{"get nodefacts", "patch nodefacts/status"}; !slices.Equal(got, want) {
		t.Errorf("actions = %v, want %v (flag_files changed)", got, want)
	}
	if flagsAfter := publishedKubelet(t, dyn, "flags"); !reflect.DeepEqual(flagsAfter, flagsBefore) {
		t.Errorf("kubelet.flags changed: %v -> %v", flagsBefore, flagsAfter)
	}
	items, ok := publishedKubelet(t, dyn, "flag_files").([]any)
	if !ok || len(items) != 2 {
		t.Fatalf("status.kubelet.flag_files = %v, want 2 items", items)
	}
	moved, _ := items[1].(map[string]any)
	if got := moved["flags"]; !reflect.DeepEqual(got, []any{"--pod-infra-container-image=registry.k8s.io/pause:3.10", "--v=2"}) {
		t.Errorf("/etc/default/kubelet item = %v", moved)
	}
}

// publishedKubelet returns a field of the published status.kubelet without recording an action.
func publishedKubelet(t *testing.T, dyn *dynamicfake.FakeDynamicClient, field string) any {
	t.Helper()
	obj, err := dyn.Resource(kube.NodeFactsResource).Get(context.Background(), "kp-control-plane", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get NodeFacts: %v", err)
	}
	dyn.ClearActions()
	v, _, _ := unstructured.NestedFieldCopy(obj.Object, "status", "kubelet", field)
	return v
}
