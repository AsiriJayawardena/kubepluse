package facts

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"slices"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	clienttesting "k8s.io/client-go/testing"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
)

type publishFixture struct {
	dyn     *dynamicfake.FakeDynamicClient
	clock   *testingclock.FakeClock
	kubelet string
	nodeErr error
	pub     *Publisher
}

func newPublishFixture(t *testing.T, dyn *dynamicfake.FakeDynamicClient) *publishFixture {
	t.Helper()
	f := &publishFixture{dyn: dyn, clock: testingclock.NewFakeClock(collectedAt), kubelet: "v1.31.4"}
	nodes := kube.NodeGetterFunc(func(context.Context) (*corev1.Node, error) {
		if f.nodeErr != nil {
			return nil, f.nodeErr
		}
		n := nodeWith("kp-control-plane", "containerd://2.1.4")
		n.Status.NodeInfo.KubeletVersion = f.kubelet
		return n, nil
	})
	writer := kube.NewStatusWriter(dyn, kube.NodeFactsResource, "NodeFacts", "kp-control-plane", nil, nodes)
	f.pub = NewPublisher(PublisherConfig{
		Collector: fixture("cp-v2", "cgroup2fs"), Nodes: nodes, Writer: writer, NodeName: "kp-control-plane",
		Interval: 10 * time.Minute, Clock: f.clock, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	return f
}

func (f *publishFixture) actions() []string {
	out := kubetest.Actions(&f.dyn.Fake)
	f.dyn.ClearActions()
	return out
}

func (f *publishFixture) object(t *testing.T) *unstructured.Unstructured {
	t.Helper()
	obj, err := f.dyn.Resource(kube.NodeFactsResource).Get(context.Background(), "kp-control-plane", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get NodeFacts: %v", err)
	}
	f.dyn.ClearActions()
	return obj
}

func TestPublisherWritesOnlyOnChange(t *testing.T) {
	f := newPublishFixture(t, kubetest.NewDynamic())
	ctx := context.Background()

	if got := f.pub.State(); got.Reason != ReasonPending || got.OK {
		t.Errorf("initial state = %+v, want Pending", got)
	}
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("first tick: %v", err)
	}
	if got, want := f.actions(), []string{"get nodefacts", "create nodefacts", "patch nodefacts/status"}; !slices.Equal(got, want) {
		t.Errorf("first publish actions = %v, want %v", got, want)
	}
	obj := f.object(t)
	if refs := obj.GetOwnerReferences(); len(refs) != 1 || refs[0].Kind != "Node" || refs[0].UID != "uid-kp-control-plane" {
		t.Errorf("ownerReferences = %+v, want the Node", refs)
	}
	status, _, _ := unstructured.NestedMap(obj.Object, "status")
	for _, absent := range []string{"node", "format"} {
		if _, ok := status[absent]; ok {
			t.Errorf("status carries %q; the object name and apiVersion give it", absent)
		}
	}
	if status["collected_at"] != "2026-12-11T10:00:00Z" || status["source"] != "agent" {
		t.Errorf("status header = %v %v", status["collected_at"], status["source"])
	}
	if mtu, _, _ := unstructured.NestedInt64(status, "cni", "mtu"); mtu != 1440 {
		t.Errorf("status.cni.mtu = %d, want 1440", mtu)
	}
	if st := f.pub.State(); !st.OK || st.Reason != ReasonPublished || !st.LastPublished.Equal(collectedAt) {
		t.Errorf("state = %+v, want Published", st)
	}

	// Within the interval and with nothing changed, a check reads only the Node.
	f.clock.Step(time.Minute)
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("check: %v", err)
	}
	if got := f.actions(); len(got) != 0 {
		t.Errorf("an unchanged check wrote: %v", got)
	}

	// The full interval passes: the facts are collected again and compared with the object (one
	// read), but they are unchanged, so no write.
	f.clock.Step(10 * time.Minute)
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("interval tick: %v", err)
	}
	if got, want := f.actions(), []string{"get nodefacts"}; !slices.Equal(got, want) {
		t.Errorf("unchanged interval actions = %v, want only the read %v", got, want)
	}

	// The kubelet is upgraded: the next check publishes at once: one read, one write.
	f.kubelet = "v1.32.0"
	f.clock.Step(time.Minute)
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("upgrade tick: %v", err)
	}
	if got, want := f.actions(), []string{"get nodefacts", "patch nodefacts/status"}; !slices.Equal(got, want) {
		t.Errorf("upgrade actions = %v, want %v", got, want)
	}
	if v, _, _ := unstructured.NestedString(f.object(t).Object, "status", "kubelet", "version"); v != "v1.32.0" {
		t.Errorf("status.kubelet.version = %q, want v1.32.0", v)
	}
}

func TestPublisherAfterRestartDoesNotRewrite(t *testing.T) {
	dyn := kubetest.NewDynamic()
	first := newPublishFixture(t, dyn)
	if err := first.pub.tick(context.Background()); err != nil {
		t.Fatalf("first agent: %v", err)
	}
	dyn.ClearActions()

	restarted := newPublishFixture(t, dyn)
	restarted.clock.Step(time.Hour) // a later collected_at, same content
	if err := restarted.pub.tick(context.Background()); err != nil {
		t.Fatalf("restarted agent: %v", err)
	}
	if got, want := restarted.actions(), []string{"get nodefacts"}; !slices.Equal(got, want) {
		t.Errorf("restart actions = %v, want only the read %v", got, want)
	}
}

func TestPublisherRecreatesDeletedObject(t *testing.T) {
	f := newPublishFixture(t, kubetest.NewDynamic())
	ctx := context.Background()
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("tick: %v", err)
	}
	if err := f.dyn.Resource(kube.NodeFactsResource).Delete(ctx, "kp-control-plane", metav1.DeleteOptions{}); err != nil {
		t.Fatalf("delete: %v", err)
	}
	f.dyn.ClearActions()
	// Nothing on the node changes: the next full-interval collection still restores the object.
	f.clock.Step(10 * time.Minute)
	if err := f.pub.tick(ctx); err != nil {
		t.Fatalf("tick after deletion: %v", err)
	}
	want := []string{"get nodefacts", "create nodefacts", "patch nodefacts/status"}
	if got := f.actions(); !slices.Equal(got, want) {
		t.Errorf("actions = %v, want %v", got, want)
	}
	if v, _, _ := unstructured.NestedString(f.object(t).Object, "status", "kubelet", "version"); v != "v1.31.4" {
		t.Errorf("restored status.kubelet.version = %q, want v1.31.4", v)
	}
}

func TestPublisherFailureStates(t *testing.T) {
	f := newPublishFixture(t, kubetest.NewDynamic())
	ctx := context.Background()

	f.nodeErr = errors.New("connection refused")
	if err := f.pub.tick(ctx); err == nil {
		t.Fatal("tick succeeded without the Node")
	}
	if st := f.pub.State(); st.OK || st.Reason != ReasonNodeUnavailable {
		t.Errorf("state = %+v, want NodeUnavailable", st)
	}

	f.nodeErr = nil
	f.dyn.PrependReactor("create", "nodefacts", func(clienttesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("forbidden")
	})
	if err := f.pub.tick(ctx); err == nil {
		t.Fatal("tick succeeded although the write failed")
	}
	if st := f.pub.State(); st.OK || st.Reason != ReasonPublishFailed {
		t.Errorf("state = %+v, want PublishFailed", st)
	}
}
