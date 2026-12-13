// Package kubetest holds fakes for the agent's Kubernetes clients. Only tests import it.
package kubetest

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	clienttesting "k8s.io/client-go/testing"

	"kubepulse.example.io/agent/internal/kube"
)

// NewDynamic returns a fake dynamic client. Its server-side apply to the "status" subresource
// replaces the stored status, which is what a forced apply by the only status manager does, and
// fails with NotFound when the object is missing, like the API server's status endpoint. The
// stock fake merges apply patches instead and cannot show that removed fields disappear.
func NewDynamic(objects ...runtime.Object) *dynamicfake.FakeDynamicClient {
	c := dynamicfake.NewSimpleDynamicClient(runtime.NewScheme(), objects...)
	c.PrependReactor("patch", "*", func(action clienttesting.Action) (bool, runtime.Object, error) {
		pa, ok := action.(clienttesting.PatchAction)
		if !ok || pa.GetPatchType() != types.ApplyPatchType || pa.GetSubresource() != "status" {
			return false, nil, nil
		}
		existing, err := c.Tracker().Get(pa.GetResource(), pa.GetNamespace(), pa.GetName())
		if err != nil {
			return true, nil, err
		}
		u, ok := existing.(*unstructured.Unstructured)
		if !ok {
			return true, nil, fmt.Errorf("kubetest: stored %T, want *unstructured.Unstructured", existing)
		}
		u = u.DeepCopy()
		dec := json.NewDecoder(bytes.NewReader(pa.GetPatch()))
		dec.UseNumber()
		var patch map[string]any
		if err := dec.Decode(&patch); err != nil {
			return true, nil, err
		}
		patch, _ = kube.NormalizeJSON(patch).(map[string]any)
		if status, ok := patch["status"]; ok {
			u.Object["status"] = status
		} else {
			delete(u.Object, "status")
		}
		if err := c.Tracker().Update(pa.GetResource(), u, pa.GetNamespace()); err != nil {
			return true, nil, err
		}
		return true, u, nil
	})
	return c
}

// Node returns a Node named name with uid and the given nodeInfo.
func Node(name string, uid types.UID, info corev1.NodeSystemInfo) *corev1.Node {
	return &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{Name: name, UID: uid},
		Status:     corev1.NodeStatus{NodeInfo: info},
	}
}

// StaticNode returns a NodeGetter that always returns node, or err when node is nil.
func StaticNode(node *corev1.Node, err error) kube.NodeGetter {
	return kube.NodeGetterFunc(func(context.Context) (*corev1.Node, error) {
		if node == nil {
			return nil, err
		}
		return node.DeepCopy(), nil
	})
}

// Actions returns "verb resource[/subresource]" for each recorded action, for compact asserts.
func Actions(f *clienttesting.Fake) []string {
	var out []string
	for _, a := range f.Actions() {
		s := a.GetVerb() + " " + a.GetResource().Resource
		if sub := a.GetSubresource(); sub != "" {
			s += "/" + sub
		}
		out = append(out, s)
	}
	return out
}
