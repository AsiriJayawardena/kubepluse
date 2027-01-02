package facts

import (
	"context"
	"errors"
	"io"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
)

// copyTree copies the fixture root src into a temporary directory and returns it.
func copyTree(t *testing.T, src string) string {
	t.Helper()
	dst := t.TempDir()
	err := filepath.WalkDir(src, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(src, p)
		if err != nil {
			return err
		}
		target := filepath.Join(dst, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o750)
		}
		b, err := os.ReadFile(p) //nolint:gosec // G304: test fixture paths
		if err != nil {
			return err
		}
		return os.WriteFile(target, b, 0o600) //nolint:gosec // G703: test fixture paths
	})
	if err != nil {
		t.Fatalf("copy fixture: %v", err)
	}
	return dst
}

func TestPublisherObservationsAndStaticPodChanges(t *testing.T) {
	root := copyTree(t, filepath.Join("testdata", "rootfs", "cp-v2"))
	collector := fixture("cp-v2", "cgroup2fs")
	collector.Paths = HostPaths(root)
	collector.Paths.Modules = filepath.Join(root, "proc", "modules")

	clock := testingclock.NewFakeClock(collectedAt)
	unschedulable := false
	nodes := kube.NodeGetterFunc(func(context.Context) (*corev1.Node, error) {
		n := nodeWith("kp-control-plane", "containerd://2.1.4")
		n.Spec.Unschedulable = unschedulable
		return n, nil
	})
	dyn := kubetest.NewDynamic()
	var seen []Observation
	pub := NewPublisher(PublisherConfig{
		Collector: collector, Nodes: nodes, NodeName: "kp-control-plane", Interval: 10 * time.Minute,
		Writer:  kube.NewStatusWriter(dyn, kube.NodeFactsResource, "NodeFacts", "kp-control-plane", nil, nodes),
		Observe: func(o Observation) { seen = append(seen, o) },
		Clock:   clock, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	ctx := context.Background()
	if err := pub.tick(ctx); err != nil {
		t.Fatalf("first tick: %v", err)
	}
	wantImages := []string{
		"etcd=registry.k8s.io/etcd:3.5.16-0",
		"kube-apiserver=registry.k8s.io/kube-apiserver:v1.31.4",
		"kube-scheduler=registry.k8s.io/kube-scheduler:v1.31.4",
	}
	if len(seen) != 1 {
		t.Fatalf("observations = %d, want 1", len(seen))
	}
	o := seen[0]
	if !o.Time.Equal(collectedAt) || o.Unschedulable || o.KubeletVersion != "v1.31.4" || o.BootID == "" {
		t.Errorf("observation = %+v", o)
	}
	if !slices.Equal(o.StaticPodImages, wantImages) {
		t.Errorf("images = %q, want %q", o.StaticPodImages, wantImages)
	}

	// A quiet check reads no manifests but still observes (here: the node is cordoned).
	dyn.ClearActions()
	unschedulable = true
	clock.Step(time.Minute)
	if err := pub.tick(ctx); err != nil {
		t.Fatalf("check: %v", err)
	}
	if got := kubetest.Actions(&dyn.Fake); len(got) != 0 {
		t.Errorf("quiet check actions = %v", got)
	}
	if len(seen) != 2 || !seen[1].Unschedulable || !slices.Equal(seen[1].StaticPodImages, wantImages) {
		t.Errorf("second observation = %+v", seen[len(seen)-1])
	}

	// kubeadm upgrades the API server: the manifest changes, so the next check collects and
	// publishes at once instead of waiting for the 10-minute interval.
	manifest := filepath.Join(root, "etc", "kubernetes", "manifests", "kube-apiserver.yaml")
	b, err := os.ReadFile(manifest) //nolint:gosec // G304: test fixture path
	if err != nil {
		t.Fatalf("read manifest: %v", err)
	}
	upgraded := strings.Replace(string(b), "kube-apiserver:v1.31.4", "kube-apiserver:v1.32.0", 1)
	if err := os.WriteFile(manifest, []byte(upgraded), 0o600); err != nil { //nolint:gosec // G703: test fixture path
		t.Fatalf("write manifest: %v", err)
	}
	clock.Step(time.Minute)
	if err := pub.tick(ctx); err != nil {
		t.Fatalf("manifest tick: %v", err)
	}
	if got, want := kubetest.Actions(&dyn.Fake), []string{"get nodefacts", "patch nodefacts/status"}; !slices.Equal(got, want) {
		t.Errorf("manifest change actions = %v, want %v", got, want)
	}
	if got := seen[len(seen)-1].StaticPodImages; !slices.Contains(got, "kube-apiserver=registry.k8s.io/kube-apiserver:v1.32.0") {
		t.Errorf("images after the upgrade = %q", got)
	}
}

func TestObservationOnFailedPublish(t *testing.T) {
	f := newPublishFixture(t, kubetest.NewDynamic())
	var seen []Observation
	f.pub.cfg.Observe = func(o Observation) { seen = append(seen, o) }
	f.nodeErr = errors.New("connection refused")
	_ = f.pub.tick(context.Background())
	if len(seen) != 0 {
		t.Errorf("observed without a Node: %+v", seen)
	}
}

func TestStaticPodStamp(t *testing.T) {
	c := fixture("cp-v2", "cgroup2fs")
	stamp := c.StaticPodStamp()
	if !strings.Contains(stamp, "kube-apiserver.yaml:") || strings.Contains(stamp, "notes.txt") {
		t.Errorf("stamp = %q, want manifests only", stamp)
	}
	if c.StaticPodStamp() != stamp {
		t.Error("stamp is not stable")
	}
	c.ReadStaticPods = false
	if c.StaticPodStamp() != "" {
		t.Error("stamp without static pods must be empty")
	}
	if StaticPodImages(nil) != nil {
		t.Error("unknown static pods must give nil images")
	}
}
