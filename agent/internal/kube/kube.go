// Package kube builds the agent's Kubernetes clients and holds the small helpers the control
// channel shares: reading the agent's own Node, and writing the status of a cluster-scoped
// KubePulse custom resource with server-side apply (docs/specs/agent-protocol.md, "Channels";
// docs/specs/crds.md).
//
// The agent uses two independent clients. The heartbeat client has its own rate limiter, so a
// burst of NodeReport or NodeFacts writes can never delay a Lease renewal.
package kube

import (
	"context"
	"errors"
	"fmt"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic"
	coordinationv1client "k8s.io/client-go/kubernetes/typed/coordination/v1"
	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
)

// Group and version of the KubePulse custom resources (docs/specs/crds.md). Keep in step with
// charts/kubepulse/crds/ and core's constant.
const (
	Group   = "kubepulse.example.io"
	Version = "v1alpha1"
)

// FieldManager is the server-side-apply field manager of every agent write.
const FieldManager = "kubepulse-agent"

// Resources the agent writes. Both kinds are cluster-scoped and named after the node.
var (
	NodeFactsResource  = schema.GroupVersionResource{Group: Group, Version: Version, Resource: "nodefacts"}
	NodeReportResource = schema.GroupVersionResource{Group: Group, Version: Version, Resource: "nodereports"}
)

// Client-side rate limits. The main client follows the node-agent budget (QPS 5, burst 10); the
// heartbeat client needs at most one request per heartbeat interval (at least 1 s) plus a Node
// read when it creates its Lease.
const (
	mainQPS        = 5
	mainBurst      = 10
	heartbeatQPS   = 2
	heartbeatBurst = 4
	requestTimeout = 30 * time.Second
)

const protobuf = "application/vnd.kubernetes.protobuf"

// Clients are the agent's API clients.
type Clients struct {
	// Core reads the agent's Node (facts, owner references).
	Core corev1client.CoreV1Interface
	// Dynamic writes NodeFacts and NodeReport.
	Dynamic dynamic.Interface
	// HeartbeatCoordination renews the heartbeat Lease. It has its own rate limiter.
	HeartbeatCoordination coordinationv1client.CoordinationV1Interface
	// HeartbeatCore reads the Node for the Lease's owner reference, with the heartbeat's limiter.
	HeartbeatCore corev1client.CoreV1Interface
}

// NewClients builds the agent's clients from base, usually rest.InClusterConfig().
func NewClients(base *rest.Config, userAgent string) (*Clients, error) {
	if base == nil {
		return nil, errors.New("kube: no REST config")
	}
	mainCfg := withLimits(base, userAgent, mainQPS, mainBurst)
	hbCfg := withLimits(base, userAgent, heartbeatQPS, heartbeatBurst)

	core, err := corev1client.NewForConfig(typed(mainCfg))
	if err != nil {
		return nil, fmt.Errorf("kube: core client: %w", err)
	}
	dyn, err := dynamic.NewForConfig(mainCfg)
	if err != nil {
		return nil, fmt.Errorf("kube: dynamic client: %w", err)
	}
	hbCoord, err := coordinationv1client.NewForConfig(typed(hbCfg))
	if err != nil {
		return nil, fmt.Errorf("kube: heartbeat client: %w", err)
	}
	hbCore, err := corev1client.NewForConfig(typed(hbCfg))
	if err != nil {
		return nil, fmt.Errorf("kube: heartbeat core client: %w", err)
	}
	return &Clients{Core: core, Dynamic: dyn, HeartbeatCoordination: hbCoord, HeartbeatCore: hbCore}, nil
}

// withLimits copies base with its own rate limiter. rest.Config builds one token bucket per
// client from QPS and Burst, so clients made from different copies never share a limiter.
func withLimits(base *rest.Config, userAgent string, qps float32, burst int) *rest.Config {
	cfg := rest.CopyConfig(base)
	cfg.QPS = qps
	cfg.Burst = burst
	cfg.RateLimiter = nil
	cfg.UserAgent = userAgent
	if cfg.Timeout == 0 {
		cfg.Timeout = requestTimeout
	}
	return cfg
}

// typed asks for protobuf, which built-in types support and which is cheaper for the API server.
// The dynamic client always uses JSON, which custom resources need.
func typed(cfg *rest.Config) *rest.Config {
	c := rest.CopyConfig(cfg)
	c.ContentType = protobuf
	c.AcceptContentTypes = protobuf + ",application/json"
	return c
}

// NodeGetter reads the agent's own Node.
type NodeGetter interface {
	GetNode(ctx context.Context) (*corev1.Node, error)
}

// NodeGetterFunc adapts a function to NodeGetter.
type NodeGetterFunc func(ctx context.Context) (*corev1.Node, error)

// GetNode calls f.
func (f NodeGetterFunc) GetNode(ctx context.Context) (*corev1.Node, error) { return f(ctx) }

// NewNodeGetter returns a NodeGetter for the Node named name. Reads use resourceVersion "0",
// which the API server answers from its watch cache without a quorum read from etcd.
func NewNodeGetter(nodes corev1client.NodesGetter, name string) NodeGetter {
	return nodeGetter{nodes: nodes, name: name}
}

type nodeGetter struct {
	nodes corev1client.NodesGetter
	name  string
}

func (g nodeGetter) GetNode(ctx context.Context) (*corev1.Node, error) {
	return g.nodes.Nodes().Get(ctx, g.name, metav1.GetOptions{ResourceVersion: "0"})
}

// NodeOwner returns an owner reference to node, so the object is garbage-collected with it.
// blockOwnerDeletion is not set: it would need delete permission on Nodes.
func NodeOwner(node *corev1.Node) metav1.OwnerReference {
	return metav1.OwnerReference{APIVersion: "v1", Kind: "Node", Name: node.Name, UID: node.UID}
}
