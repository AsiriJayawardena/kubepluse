package kube

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"

	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic"
)

// StatusWriter writes the status of one cluster-scoped custom resource named after the node.
//
// The first Write creates the object (metadata only: name, labels and an owner reference to the
// Node, so it is garbage-collected with the node). Every Write then applies the whole status
// with server-side apply, field manager "kubepulse-agent" and force, so fields the agent stops
// sending are removed. One Write is one request once the object exists.
type StatusWriter struct {
	client   dynamic.NamespaceableResourceInterface
	gvk      schema.GroupVersionKind
	name     string
	labels   map[string]string
	nodes    NodeGetter
	exists   bool
}

// NewStatusWriter returns a writer for the object of kind kind (in Group/Version) named name.
// nodes supplies the owner reference when the object has to be created.
func NewStatusWriter(client dynamic.Interface, gvr schema.GroupVersionResource, kind, name string,
	labels map[string]string, nodes NodeGetter,
) *StatusWriter {
	return &StatusWriter{
		client: client.Resource(gvr),
		gvk:    gvr.GroupVersion().WithKind(kind),
		name:   name,
		labels: labels,
		nodes:  nodes,
	}
}

// Write applies status. It creates the object first when needed, and recreates it once when it
// was deleted since the last write.
func (w *StatusWriter) Write(ctx context.Context, status map[string]any) error {
	for attempt := 0; ; attempt++ {
		if !w.exists {
			if err := w.create(ctx); err != nil {
				return err
			}
		}
		obj := w.object()
		obj.Object["status"] = status
		_, err := w.client.ApplyStatus(ctx, w.name, obj, metav1.ApplyOptions{FieldManager: FieldManager, Force: true})
		if err == nil {
			return nil
		}
		if apierrors.IsNotFound(err) && attempt == 0 {
			w.exists = false
			continue
		}
		return fmt.Errorf("apply %s %s status: %w", w.gvk.Kind, w.name, err)
	}
}

// Status returns the object's current status; found is false when the object or its status is
// absent.
func (w *StatusWriter) Status(ctx context.Context) (status map[string]any, found bool, err error) {
	obj, err := w.client.Get(ctx, w.name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		w.exists = false
		return nil, false, nil
	}
	if err != nil {
		return nil, false, fmt.Errorf("get %s %s: %w", w.gvk.Kind, w.name, err)
	}
	w.exists = true
	status, found, err = unstructured.NestedMap(obj.Object, "status")
	if err != nil {
		return nil, false, fmt.Errorf("%s %s: status: %w", w.gvk.Kind, w.name, err)
	}
	return status, found, nil
}

func (w *StatusWriter) create(ctx context.Context) error {
	node, err := w.nodes.GetNode(ctx)
	if err != nil {
		return fmt.Errorf("create %s %s: read node for the owner reference: %w", w.gvk.Kind, w.name, err)
	}
	obj := w.object()
	if len(w.labels) > 0 {
		obj.SetLabels(w.labels)
	}
	obj.SetOwnerReferences([]metav1.OwnerReference{NodeOwner(node)})
	_, err = w.client.Create(ctx, obj, metav1.CreateOptions{FieldManager: FieldManager})
	if err != nil && !apierrors.IsAlreadyExists(err) {
		return fmt.Errorf("create %s %s: %w", w.gvk.Kind, w.name, err)
	}
	w.exists = true
	return nil
}

func (w *StatusWriter) object() *unstructured.Unstructured {
	obj := &unstructured.Unstructured{Object: map[string]any{}}
	obj.SetGroupVersionKind(w.gvk)
	obj.SetName(w.name)
	return obj
}

// ToJSONMap converts v (a struct with JSON tags, or a map) into the JSON value types that
// unstructured objects accept (map[string]any, []any, string, bool, int64, float64), dropping
// null values from maps. Custom resources prune nulls anyway; readers treat an absent field as
// null (docs/specs/crds.md).
func ToJSONMap(v any) (map[string]any, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	dec := json.NewDecoder(&buf)
	dec.UseNumber()
	var out any
	if err := dec.Decode(&out); err != nil {
		return nil, err
	}
	m, ok := NormalizeJSON(out).(map[string]any)
	if !ok {
		return nil, fmt.Errorf("kube: %T is not a JSON object", v)
	}
	return m, nil
}

// NormalizeJSON converts json.Number to int64 (integers) or float64, and drops null values from
// maps, recursively. Other values are returned unchanged.
func NormalizeJSON(v any) any {
	switch x := v.(type) {
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, child := range x {
			if child == nil {
				continue
			}
			out[k] = NormalizeJSON(child)
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, child := range x {
			out[i] = NormalizeJSON(child)
		}
		return out
	case json.Number:
		s := x.String()
		if !strings.ContainsAny(s, ".eE") {
			if n, err := strconv.ParseInt(s, 10, 64); err == nil {
				return n
			}
		}
		if f, err := x.Float64(); err == nil {
			return f
		}
		return s
	case int:
		return int64(x)
	default:
		return v
	}
}

// Hash returns a hex SHA-256 of v's canonical JSON form (map keys sorted, nulls dropped, numbers
// normalized), so equal content gives equal hashes whether it was built locally or read back
// from the API server.
func Hash(v any) (string, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return "", err
	}
	dec := json.NewDecoder(&buf)
	dec.UseNumber()
	var generic any
	if err := dec.Decode(&generic); err != nil {
		return "", err
	}
	canonical, err := json.Marshal(NormalizeJSON(generic))
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(canonical)
	return hex.EncodeToString(sum[:]), nil
}
