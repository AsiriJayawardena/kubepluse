package facts

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/types"

	"kubepulse.example.io/agent/internal/kube/kubetest"
)

var collectedAt = time.Date(2026, 12, 11, 10, 0, 0, 0, time.UTC)

// fixture returns a collector over testdata/rootfs/<name> whose cgroup mount has file-system
// type fsType ("" makes statfs fail).
func fixture(name, fsType string) *Collector {
	root := filepath.Join("testdata", "rootfs", name)
	paths := HostPaths(root)
	paths.Modules = filepath.Join(root, "proc", "modules")
	return &Collector{
		Paths:             paths,
		ReadKubeletConfig: true,
		ReadStaticPods:    true,
		StatFS: func(string) (string, error) {
			if fsType == "" {
				return "", errors.New("statfs failed")
			}
			return fsType, nil
		},
	}
}

func nodeWith(name, runtime string) *corev1.Node {
	return kubetest.Node(name, types.UID("uid-"+name), corev1.NodeSystemInfo{
		ContainerRuntimeVersion: runtime,
		KernelVersion:           "6.8.0-45-generic",
		OSImage:                 "Debian GNU/Linux 12 (bookworm)",
		KubeletVersion:          "v1.31.4",
	})
}

func marshal(t *testing.T, r Record) []byte {
	t.Helper()
	b, err := r.MarshalIndent()
	if err != nil {
		t.Fatalf("marshal: %v", err)
	}
	return b
}

func jsonValue(t *testing.T, b []byte) any {
	t.Helper()
	v, err := decodeJSON(b)
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	return v
}

// TestCollectGolden checks the control-plane fixture against the golden record, which core's
// parity test parses with the Python reader.
func TestCollectGolden(t *testing.T) {
	rec, _ := fixture("cp-v2", "cgroup2fs").Collect("kp-control-plane", nodeWith("kp-control-plane", "containerd://2.1.4"), collectedAt)
	got := marshal(t, rec)
	want, err := os.ReadFile(filepath.Join("testdata", "golden", "nodefacts-cp-v2.json"))
	if err != nil {
		t.Fatalf("read golden: %v", err)
	}
	if !reflect.DeepEqual(jsonValue(t, got), jsonValue(t, want)) {
		t.Errorf("record differs from testdata/golden/nodefacts-cp-v2.json; got:\n%s", got)
	}
	if strings.Contains(string(got), "FIXTURE-SECRET") {
		t.Errorf("a fixture secret survived redaction:\n%s", got)
	}
	// Both environment files, an empty assignment and two assignments in one file.
	checkFlagFiles(t, rec.Kubelet)
	if len(rec.Kubelet.FlagFiles) != 3 {
		t.Errorf("kubelet.flag_files = %+v, want 3 items", rec.Kubelet.FlagFiles)
	}
	// Collecting the same host twice gives the same content hash, whatever the time.
	again, _ := fixture("cp-v2", "cgroup2fs").Collect("kp-control-plane", nodeWith("kp-control-plane", "containerd://2.1.4"), collectedAt.Add(time.Hour))
	if h1, h2 := hashOf(t, rec), hashOf(t, again); h1 != h2 {
		t.Errorf("content hash depends on collected_at: %s vs %s", h1, h2)
	}
}

func hashOf(t *testing.T, r Record) string {
	t.Helper()
	s, err := r.Status()
	if err != nil {
		t.Fatalf("status: %v", err)
	}
	h, err := contentHash(s)
	if err != nil {
		t.Fatalf("hash: %v", err)
	}
	return h
}

func TestCollectFixtures(t *testing.T) {
	tests := []struct {
		name, rootfs, fsType, runtime string
		check                         func(t *testing.T, r Record)
	}{
		{
			name: "cgroup v2, containerd 2.x, control plane", rootfs: "cp-v2", fsType: "cgroup2fs", runtime: "containerd://2.1.4",
			check: func(t *testing.T, r Record) {
				expectStr(t, "cgroup.version", r.Cgroup.Version, "v2")
				expectStr(t, "runtime.name", r.Runtime.Name, "containerd")
				expectStr(t, "runtime.version", r.Runtime.Version, "2.1.4")
				if len(r.StaticPods) != 3 {
					t.Errorf("static_pods = %d, want 3", len(r.StaticPods))
				}
			},
		},
		{
			name: "cgroup v1, containerd 1.7, worker", rootfs: "worker-v1", fsType: "tmpfs", runtime: "containerd://1.7.24",
			check: func(t *testing.T, r Record) {
				expectStr(t, "cgroup.fs_type", r.Cgroup.FSType, "tmpfs")
				expectStr(t, "cgroup.version", r.Cgroup.Version, "v1")
				expectStr(t, "runtime.version", r.Runtime.Version, "1.7.24")
				expectStr(t, "boot_id", r.BootID, "0f1e2d3c-2222-4aaa-8bbb-000000000002")
				wantFlags := []string{
					"--container-runtime-endpoint=unix:///var/run/containerd/containerd.sock",
					"--pod-infra-container-image=registry.k8s.io/pause:3.9",
					"--node-ip=10.0.0.7",
					"--bootstrap-token=<redacted>",
				}
				if !slices.Equal(r.Kubelet.Flags, wantFlags) {
					t.Errorf("kubelet.flags = %q, want %q", r.Kubelet.Flags, wantFlags)
				}
				// The unterminated KUBELET_EXTRA_ARGS and OTHER_VAR give no item; the token is
				// redacted inside flag_files as in kubelet.flags.
				wantItems := []FlagFile{
					{File: KubeadmFlagsEnv, Var: "KUBELET_KUBEADM_ARGS", Flags: wantFlags[:2]},
					{File: EtcDefaultKubelet, Var: "KUBELET_EXTRA_ARGS", Flags: wantFlags[2:]},
				}
				if !reflect.DeepEqual(r.Kubelet.FlagFiles, wantItems) {
					t.Errorf("kubelet.flag_files = %+v, want %+v", r.Kubelet.FlagFiles, wantItems)
				}
				checkFlagFiles(t, r.Kubelet)
				if r.StaticPods == nil || len(r.StaticPods) != 0 {
					t.Errorf("static_pods = %#v, want known-empty []", r.StaticPods)
				}
				if !slices.Equal(r.CNI.ConfigFiles, []string{"10-flannel.conflist"}) || r.CNI.MTU != nil {
					t.Errorf("cni = %+v, want one conflist and no mtu", r.CNI)
				}
				if r.KernelModules != nil {
					t.Errorf("kernel_modules = %q, want null (unreadable)", r.KernelModules)
				}
				if r.Kubelet.Config["cgroupDriver"] != "cgroupfs" {
					t.Errorf("kubelet.config = %v", r.Kubelet.Config)
				}
			},
		},
		{
			name: "unparsable static pod and missing files", rootfs: "broken", fsType: "", runtime: "cri-o://1.31.0",
			check: func(t *testing.T, r Record) {
				if r.StaticPods != nil {
					t.Errorf("static_pods = %#v, want null when any manifest fails to parse", r.StaticPods)
				}
				if r.Cgroup.FSType != nil || r.Cgroup.Version != nil {
					t.Errorf("cgroup = %+v, want nulls when statfs fails", r.Cgroup)
				}
				if r.Kubelet.Config != nil || r.Kubelet.Flags != nil || r.Kubelet.FlagFiles != nil {
					t.Errorf("kubelet = %+v, want null config, flags and flag_files when the files are absent", r.Kubelet)
				}
				if r.CNI.ConfigFiles == nil || len(r.CNI.ConfigFiles) != 0 || r.CNI.MTU != nil {
					t.Errorf("cni = %+v, want known-empty config_files", r.CNI)
				}
				if r.BootID != nil {
					t.Errorf("boot_id = %q, want null", *r.BootID)
				}
				expectStr(t, "runtime.name", r.Runtime.Name, "cri-o")
			},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			r, _ := fixture(tc.rootfs, tc.fsType).Collect("n", nodeWith("n", tc.runtime), collectedAt)
			if r.Format != Format || r.Source != SourceAgent || r.Node != "n" {
				t.Errorf("header = %q %q %q", r.Format, r.Source, r.Node)
			}
			tc.check(t, r)
		})
	}
}

func TestCollectOptionsAndLimits(t *testing.T) {
	c := fixture("cp-v2", "cgroup2fs")
	c.ReadKubeletConfig, c.ReadStaticPods = false, false
	r, _ := c.Collect("n", nil, collectedAt)
	if r.Kubelet.Config != nil || r.Kubelet.Flags != nil || r.Kubelet.FlagFiles != nil || r.StaticPods != nil {
		t.Errorf("disabled sources were read: kubelet %+v, static_pods %v", r.Kubelet, r.StaticPods)
	}
	if r.Runtime.Name != nil || r.Kernel != nil || r.Kubelet.Version != nil {
		t.Errorf("node facts without a Node: runtime %+v kernel %v", r.Runtime, r.Kernel)
	}

	c = fixture("cp-v2", "cgroup2fs")
	c.MaxFileBytes = 64
	r, notes := c.Collect("n", nil, collectedAt)
	if r.Kubelet.Config != nil || r.StaticPods != nil {
		t.Errorf("files over the size cap were used: config %v, static_pods %v", r.Kubelet.Config, r.StaticPods)
	}
	if len(notes) == 0 {
		t.Error("no notes for unknown facts")
	}
	for _, n := range notes {
		if strings.Contains(n, "FIXTURE-SECRET") {
			t.Errorf("note leaks content: %q", n)
		}
	}
}

func TestParseStaticPodComponent(t *testing.T) {
	doc := func(label any, container string) any {
		v, err := decodeJSON([]byte(`{"metadata": {"name": "pod-name", "labels": {"component": ` + mustJSON(label) + `}},
			"spec": {"containers": [{"name": "` + container + `", "image": "img", "command": ["bin", "--a", "b"]}]}}`))
		if err != nil {
			panic(err)
		}
		return v
	}
	tests := []struct {
		doc  any
		want *string
	}{
		{doc("kube-apiserver", "c"), ptr("kube-apiserver")},
		{doc("", "container-name"), ptr("container-name")},
		{doc(nil, ""), ptr("pod-name")},
		{doc(5, "c"), nil}, // truthy but not a string: null, like the Python collector
	}
	for i, tc := range tests {
		pod, ok := parseStaticPod(tc.doc)
		if !ok {
			t.Fatalf("case %d: not parsed", i)
		}
		if !reflect.DeepEqual(pod.Component, tc.want) {
			t.Errorf("case %d: component = %v, want %v", i, deref(pod.Component), deref(tc.want))
		}
		if !slices.Equal(pod.Flags, []string{"--a=b"}) {
			t.Errorf("case %d: flags = %q", i, pod.Flags)
		}
	}
	if _, ok := parseStaticPod([]any{"x"}); ok {
		t.Error("a list parsed as a manifest")
	}
	if _, ok := parseStaticPod(nil); ok {
		t.Error("an empty document parsed as a manifest")
	}
}

func mustJSON(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return string(b)
}

func TestLoadYAML(t *testing.T) {
	tests := []struct {
		in      string
		want    any
		wantErr bool
	}{
		{in: "", want: nil},
		{in: "# only a comment\n", want: nil},
		{in: "a: 1\nb: [x, 2.5]\n", want: map[string]any{"a": int64(1), "b": []any{"x", 2.5}}},
		{in: "---\na: yes\n", want: map[string]any{"a": true}},
		{in: `{"a": 1}`, want: map[string]any{"a": int64(1)}},
		{in: "a: 1\n---\nb: 2\n", wantErr: true},
		{in: "a: [unclosed\n", wantErr: true},
	}
	for _, tc := range tests {
		got, err := loadYAML([]byte(tc.in))
		if (err != nil) != tc.wantErr {
			t.Errorf("loadYAML(%q) error = %v, wantErr %v", tc.in, err, tc.wantErr)
			continue
		}
		if !tc.wantErr && !reflect.DeepEqual(got, tc.want) {
			t.Errorf("loadYAML(%q) = %#v, want %#v", tc.in, got, tc.want)
		}
	}
}

func TestParseCNIMTU(t *testing.T) {
	tests := map[string]*int64{
		`{"mtu": 1450}`: ptr(int64(1450)),
		`{"plugins": [{"type": "a"}, {"mtu": 8951}]}`: ptr(int64(8951)),
		`{"mtu": 0, "plugins": [{"mtu": 1400}]}`:      ptr(int64(1400)),
		`{"mtu": 1440.0}`:                             nil,
		`{"mtu": true}`:                               nil,
		`{"mtu": "1440"}`:                             nil,
		`{"plugins": {"mtu": 1}}`:                     nil,
		`[1, 2]`:                                      nil,
		`not json`:                                    nil,
	}
	for in, want := range tests {
		if got := parseCNIMTU([]byte(in)); !reflect.DeepEqual(got, want) {
			t.Errorf("parseCNIMTU(%s) = %v, want %v", in, got, want)
		}
	}
}

func TestParseRuntimeVersion(t *testing.T) {
	tests := map[string]Runtime{
		"":                    {},
		"containerd://1.7.24": {Name: ptr("containerd"), Version: ptr("1.7.24")},
		"containerd://2.1.4":  {Name: ptr("containerd"), Version: ptr("2.1.4")},
		"docker://":           {Name: ptr("docker")},
		"1.2.3":               {Version: ptr("1.2.3")},
	}
	for in, want := range tests {
		if got := parseRuntimeVersion(in); !reflect.DeepEqual(got, want) {
			t.Errorf("parseRuntimeVersion(%q) = %+v, want %+v", in, got, want)
		}
	}
}

func TestParseKubeletEnvAndLines(t *testing.T) {
	text := "KUBELET_KUBEADM_ARGS=\"--a=1 --b 2\"\r\nexport KUBELET_EXTRA_ARGS='--c=3'\rIGNORED=\"--d=4\"\n  KUBELET_EXTRA_ARGS=\"--bad\n"
	want := []FlagFile{
		{Var: "KUBELET_KUBEADM_ARGS", Flags: []string{"--a=1", "--b=2"}},
		{Var: "KUBELET_EXTRA_ARGS", Flags: []string{"--c=3"}},
	}
	if got := parseKubeletEnv(text); !reflect.DeepEqual(got, want) {
		t.Errorf("parseKubeletEnv = %+v, want %+v", got, want)
	}
	if got := parseKubeletEnv(""); got == nil || len(got) != 0 {
		t.Errorf("parseKubeletEnv(\"\") = %#v, want []", got)
	}
	if got := pySplitLines("a\nb\r\nc\rd\n"); !slices.Equal(got, []string{"a", "b", "c", "d"}) {
		t.Errorf("pySplitLines = %q", got)
	}
	if got := parseKernelModules("b 1\na 2\n\nb 3\n"); !slices.Equal(got, []string{"a", "b"}) {
		t.Errorf("parseKernelModules = %q", got)
	}
}

func expectStr(t *testing.T, field string, got *string, want string) {
	t.Helper()
	if got == nil || *got != want {
		t.Errorf("%s = %v, want %q", field, deref(got), want)
	}
}
