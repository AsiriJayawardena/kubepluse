package kube_test

import (
	"context"
	"errors"
	"reflect"
	"slices"
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/client-go/rest"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
)

func TestStatusWriterReplacesStatus(t *testing.T) {
	dyn := kubetest.NewDynamic()
	node := kubetest.StaticNode(kubetest.Node("worker-1", "uid-1", corev1.NodeSystemInfo{}), nil)
	w := kube.NewStatusWriter(dyn, kube.NodeReportResource, "NodeReport", "worker-1",
		map[string]string{"app.kubernetes.io/name": "kubepulse-agent"}, node)
	ctx := context.Background()

	if _, found, err := w.Status(ctx); err != nil || found {
		t.Fatalf("Status before create = found %v, err %v; want not found", found, err)
	}
	if err := w.Write(ctx, map[string]any{"a": int64(1), "b": map[string]any{"c": "x"}}); err != nil {
		t.Fatalf("first write: %v", err)
	}
	if err := w.Write(ctx, map[string]any{"a": int64(2)}); err != nil {
		t.Fatalf("second write: %v", err)
	}
	got, err := dyn.Resource(kube.NodeReportResource).Get(ctx, "worker-1", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get: %v", err)
	}
	if got.GetAPIVersion() != "kubepulse.example.io/v1alpha1" || got.GetKind() != "NodeReport" {
		t.Errorf("object type = %s %s", got.GetAPIVersion(), got.GetKind())
	}
	if got.GetLabels()["app.kubernetes.io/name"] != "kubepulse-agent" {
		t.Errorf("labels = %v", got.GetLabels())
	}
	status, _, _ := unstructured.NestedMap(got.Object, "status")
	if !reflect.DeepEqual(status, map[string]any{"a": int64(2)}) {
		t.Errorf("status = %v, want the second write only (b removed)", status)
	}

	var applies int
	for _, a := range dyn.Actions() {
		if a.GetVerb() == "patch" && a.GetSubresource() == "status" {
			applies++
		}
	}
	if applies != 2 {
		t.Errorf("status applies = %d, want 2", applies)
	}
	if got := kubetest.Actions(&dyn.Fake); slices.Index(got, "create nodereports") != 1 {
		t.Errorf("actions = %v, want one create after the first read", got)
	}
}

func TestStatusWriterNeedsTheNode(t *testing.T) {
	w := kube.NewStatusWriter(kubetest.NewDynamic(), kube.NodeFactsResource, "NodeFacts", "worker-1", nil,
		kubetest.StaticNode(nil, errors.New("forbidden")))
	if err := w.Write(context.Background(), map[string]any{}); err == nil {
		t.Fatal("created an object without its owner reference")
	}
}

func TestToJSONMapAndHash(t *testing.T) {
	type inner struct {
		N *int64   `json:"n"`
		F float64  `json:"f"`
		L []string `json:"l"`
	}
	v := struct {
		S     string         `json:"s"`
		Inner inner          `json:"inner"`
		M     map[string]any `json:"m"`
	}{S: "<x>", Inner: inner{F: 0.5}, M: map[string]any{"k": 7, "nil": nil}}
	got, err := kube.ToJSONMap(v)
	if err != nil {
		t.Fatalf("ToJSONMap: %v", err)
	}
	want := map[string]any{"s": "<x>", "inner": map[string]any{"f": 0.5}, "m": map[string]any{"k": int64(7)}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("ToJSONMap = %#v, want %#v", got, want)
	}
	// The map form and the struct form hash the same, as do int64 and float64 of one value.
	h1, _ := kube.Hash(v)
	h2, _ := kube.Hash(got)
	if h1 != h2 {
		t.Errorf("Hash differs between a struct and its map form")
	}
	h3, _ := kube.Hash(map[string]any{"a": int64(3)})
	h4, _ := kube.Hash(map[string]any{"a": float64(3)})
	if h3 != h4 {
		t.Errorf("Hash differs between int64 and float64 of the same number")
	}
	if _, err := kube.ToJSONMap([]int{1}); err == nil {
		t.Error("ToJSONMap accepted a list")
	}
}

func TestNewClients(t *testing.T) {
	if _, err := kube.NewClients(nil, "ua"); err == nil {
		t.Error("NewClients(nil) succeeded")
	}
	c, err := kube.NewClients(&rest.Config{Host: "https://127.0.0.1:6443"}, "kubepulse-agent/test")
	if err != nil {
		t.Fatalf("NewClients: %v", err)
	}
	if c.Core == nil || c.Dynamic == nil || c.HeartbeatCoordination == nil || c.HeartbeatCore == nil {
		t.Errorf("clients = %+v, want all set", c)
	}
}
