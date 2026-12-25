package facts

import (
	"bytes"
	"encoding/json"

	"kubepulse.example.io/agent/internal/kube"
)

// Format is the record format (docs/specs/data-formats.md §2).
const Format = "kubepulse-nodefacts/v1"

// SourceAgent is the record source the agent writes.
const SourceAgent = "agent"

// Record is a kubepulse-nodefacts/v1 record. Nil pointers, maps and slices are null (unknown);
// non-nil empty slices are known to be empty. Field order follows the Python reader's to_dict.
type Record struct {
	Format        string      `json:"format,omitempty"`
	Node          string      `json:"node,omitempty"`
	Source        string      `json:"source"`
	CollectedAt   *string     `json:"collected_at"`
	Cgroup        Cgroup      `json:"cgroup"`
	Runtime       Runtime     `json:"runtime"`
	Kernel        *string     `json:"kernel"`
	OSImage       *string     `json:"os_image"`
	BootID        *string     `json:"boot_id"`
	Kubelet       Kubelet     `json:"kubelet"`
	StaticPods    []StaticPod `json:"static_pods"`
	CNI           CNI         `json:"cni"`
	KernelModules []string    `json:"kernel_modules"`
}

// Cgroup holds the cgroup file-system type (`stat -f -c %T /sys/fs/cgroup`) and version.
type Cgroup struct {
	FSType  *string `json:"fs_type"`
	Version *string `json:"version"`
}

// Runtime is the container runtime from Node status.nodeInfo.containerRuntimeVersion.
type Runtime struct {
	Name    *string `json:"name"`
	Version *string `json:"version"`
}

// Kubelet holds the kubelet version, its redacted config file, its redacted flags and where each
// flag comes from. Flags is FlagFiles' flags concatenated in order whenever FlagFiles is known;
// FlagFiles is nil whenever Flags is.
type Kubelet struct {
	Version   *string        `json:"version"`
	Config    map[string]any `json:"config"`
	Flags     []string       `json:"flags"`
	FlagFiles []FlagFile     `json:"flag_files"`
}

// FlagFile is one KUBELET_KUBEADM_ARGS or KUBELET_EXTRA_ARGS assignment in a kubelet environment
// file (kubelet.flag_files, data-formats §2).
type FlagFile struct {
	// File is the file's path on the node, never the collector's mount path.
	File string `json:"file"`
	// Var is the assigned variable.
	Var string `json:"var"`
	// Flags are the assignment's flags, normalized and redacted like kubelet.flags; never nil.
	Flags []string `json:"flags"`
}

// StaticPod is one static pod manifest: component, image and redacted flags.
type StaticPod struct {
	Component *string  `json:"component"`
	Image     *string  `json:"image"`
	Flags     []string `json:"flags"`
}

// CNI holds the CNI config file names and the MTU of the first one.
type CNI struct {
	ConfigFiles []string `json:"config_files"`
	MTU         *int64   `json:"mtu"`
}

// MarshalIndent returns the record as indented JSON without HTML escaping, ending in a newline.
func (r Record) MarshalIndent() ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(r); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

// Status returns the NodeFacts status: the record without node and format (the object name
// gives the node; its apiVersion versions the shape), with null fields omitted
// (docs/specs/data-formats.md §2, docs/specs/crds.md).
func (r Record) Status() (map[string]any, error) {
	r.Format, r.Node = "", ""
	return kube.ToJSONMap(r)
}

// contentHash hashes a status without collected_at, so two collections with the same content
// hash equally. It accepts a status built locally or read back from the API server.
func contentHash(status map[string]any) (string, error) {
	c := make(map[string]any, len(status))
	for k, v := range status {
		if k != "collected_at" {
			c[k] = v
		}
	}
	return kube.Hash(c)
}

func ptr[T any](v T) *T { return &v }
