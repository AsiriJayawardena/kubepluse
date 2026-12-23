package storeaddr

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/kubernetes/fake"
	clienttesting "k8s.io/client-go/testing"
)

const (
	ns     = "kubepulse-system"
	name   = "kubepulse-vm"
	dnsURL = "http://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write"
)

// service returns the Service namespace/name with clusterIP and TCP ports.
func service(clusterIP string, ports ...int32) *corev1.Service {
	svc := &corev1.Service{
		ObjectMeta: metav1.ObjectMeta{Namespace: ns, Name: name},
		Spec:       corev1.ServiceSpec{Type: corev1.ServiceTypeClusterIP, ClusterIP: clusterIP},
	}
	for _, p := range ports {
		svc.Spec.Ports = append(svc.Spec.Ports, corev1.ServicePort{Port: p})
	}
	return svc
}

// failing returns a clientset whose Service gets fail with err.
func failing(err error) *fake.Clientset {
	cs := fake.NewClientset()
	cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		return true, nil, err
	})
	return cs
}

var svcGR = schema.GroupResource{Resource: "services"}

func TestResolve(t *testing.T) {
	udp := service("10.96.12.34", 8428)
	udp.Spec.Ports[0].Protocol = corev1.ProtocolUDP
	external := service("", 8428)
	external.Spec.Type = corev1.ServiceTypeExternalName
	external.Spec.ExternalName = "vm.example.org"
	external.Spec.ClusterIP = ""
	explicitTCP := service("10.96.12.34", 9090, 8428)
	explicitTCP.Spec.Ports[1].Protocol = corev1.ProtocolTCP

	tests := []struct {
		name       string
		objects    []runtime.Object
		cs         *fake.Clientset // overrides objects
		url        string
		wantURL    string
		wantMode   string
		wantReason string
	}{
		{
			name: "ClusterIP serving the port", objects: []runtime.Object{service("10.96.12.34", 8428)},
			url: dnsURL, wantURL: "http://10.96.12.34:8428/api/v1/write", wantMode: ModeService,
		},
		{
			name: "path and query kept", objects: []runtime.Object{service("10.96.12.34", 8428)},
			url:     "http://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write?extra_label=a%3Db&x=1",
			wantURL: "http://10.96.12.34:8428/api/v1/write?extra_label=a%3Db&x=1", wantMode: ModeService,
		},
		{
			name: "IPv6 ClusterIP in brackets", objects: []runtime.Object{service("fd00:10:96::1a2b", 8428)},
			url: dnsURL, wantURL: "http://[fd00:10:96::1a2b]:8428/api/v1/write", wantMode: ModeService,
		},
		{
			name: "default http port without a port in the URL", objects: []runtime.Object{service("10.96.0.7", 80)},
			url: "http://kubepulse-vm.kubepulse-system.svc/api/v1/write", wantURL: "http://10.96.0.7/api/v1/write", wantMode: ModeService,
		},
		{
			name: "default https port, IPv6, no port in the URL", objects: []runtime.Object{service("fd00::5", 443)},
			url: "https://kubepulse-vm.kubepulse-system.svc/api/v1/write", wantURL: "https://[fd00::5]/api/v1/write", wantMode: ModeService,
		},
		{
			name: "one of several ports, explicit TCP", objects: []runtime.Object{explicitTCP},
			url: dnsURL, wantURL: "http://10.96.12.34:8428/api/v1/write", wantMode: ModeService,
		},
		{
			name: "surrounding whitespace in the URL is dropped", objects: []runtime.Object{service("10.96.12.34", 8428)},
			url: " " + dnsURL + "\n", wantURL: "http://10.96.12.34:8428/api/v1/write", wantMode: ModeService,
		},
		{
			name: "headless", objects: []runtime.Object{service(corev1.ClusterIPNone, 8428)},
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonHeadless,
		},
		{
			name: "no ClusterIP", objects: []runtime.Object{service("", 8428)},
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonNoClusterIP,
		},
		{
			name: "ExternalName", objects: []runtime.Object{external},
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonExternalName,
		},
		{
			name: "port mismatch", objects: []runtime.Object{service("10.96.12.34", 9090)},
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonPortNotServed,
		},
		{
			name: "port served over UDP only", objects: []runtime.Object{udp},
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonPortNotServed,
		},
		{
			name: "missing Service", url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonNotFound,
		},
		{
			name: "403", cs: failing(apierrors.NewForbidden(svcGR, name, errors.New("RBAC: access denied"))),
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonForbidden,
		},
		{
			name: "401", cs: failing(apierrors.NewUnauthorized("token expired")),
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonUnauthorized,
		},
		{
			name: "server timeout", cs: failing(apierrors.NewTimeoutError("busy", 1)),
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonTimeout,
		},
		{
			name: "other API error", cs: failing(apierrors.NewInternalError(errors.New("etcd"))),
			url: dnsURL, wantURL: dnsURL, wantMode: ModeDNS, wantReason: ReasonAPIError,
		},
		{
			name: "not a URL", objects: []runtime.Object{service("10.96.12.34", 8428)},
			url: "kubepulse-vm:8428", wantURL: "kubepulse-vm:8428", wantMode: ModeDNS, wantReason: ReasonInvalidURL,
		},
		{
			name: "unsupported scheme", objects: []runtime.Object{service("10.96.12.34", 8428)},
			url: "ftp://kubepulse-vm.kubepulse-system.svc:8428/x", wantURL: "ftp://kubepulse-vm.kubepulse-system.svc:8428/x",
			wantMode: ModeDNS, wantReason: ReasonInvalidURL,
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			cs := tc.cs
			if cs == nil {
				cs = fake.NewClientset(tc.objects...)
			}
			got := Resolve(context.Background(), cs.CoreV1(), ns, name, tc.url)
			if got.URL != tc.wantURL || got.Mode != tc.wantMode || got.Reason != tc.wantReason {
				t.Errorf("Resolve = %+v, want URL %q mode %q reason %q", got, tc.wantURL, tc.wantMode, tc.wantReason)
			}
			if (got.Mode == ModeService) != got.ClusterIP.IsValid() {
				t.Errorf("ClusterIP %v with mode %s", got.ClusterIP, got.Mode)
			}
		})
	}
}

// TestResolveTimeout: a lookup that never returns is abandoned when the context ends, and the
// DNS URL is kept.
func TestResolveTimeout(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	cs := fake.NewClientset(service("10.96.12.34", 8428))
	cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		<-release // a request that hangs; the fake ignores the context
		return true, nil, errors.New("released")
	})
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	start := time.Now()
	got := Resolve(ctx, cs.CoreV1(), ns, name, dnsURL)
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Fatalf("Resolve took %v; the timeout was not applied", elapsed)
	}
	if got.URL != dnsURL || got.Mode != ModeDNS || got.Reason != ReasonTimeout {
		t.Errorf("Resolve = %+v, want the DNS URL with reason timeout", got)
	}

	canceled, stop := context.WithCancel(context.Background())
	stop()
	if got := Resolve(canceled, cs.CoreV1(), ns, name, dnsURL); got.Reason != ReasonCanceled || got.URL != dnsURL {
		t.Errorf("Resolve with a canceled context = %+v, want reason canceled", got)
	}
}

func TestResolveNilClient(t *testing.T) {
	got := Resolve(context.Background(), nil, ns, name, dnsURL)
	if got.URL != dnsURL || got.Mode != ModeDNS || got.Reason != ReasonNoClient {
		t.Errorf("Resolve without a client = %+v", got)
	}
}

func TestResolveUsesTheWatchCache(t *testing.T) {
	cs := fake.NewClientset(service("10.96.12.34", 8428))
	_ = Resolve(context.Background(), cs.CoreV1(), ns, name, dnsURL)
	acts := cs.Actions()
	if len(acts) != 1 || acts[0].GetVerb() != "get" || acts[0].GetResource().Resource != "services" || acts[0].GetNamespace() != ns {
		t.Fatalf("actions = %v, want one get of services in %s", acts, ns)
	}
	get, ok := acts[0].(clienttesting.GetAction)
	if !ok {
		t.Fatalf("action %T is not a get", acts[0])
	}
	if got := get.GetName(); got != name {
		t.Errorf("got Service %q, want %q", got, name)
	}
}

func TestWriteFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "remote-write-url")
	for _, content := range []string{"http://10.96.12.34:8428/api/v1/write", dnsURL} {
		if err := WriteFile(path, content); err != nil {
			t.Fatalf("WriteFile: %v", err)
		}
		raw, err := os.ReadFile(path) //nolint:gosec // G304: the test's own temporary directory
		if err != nil {
			t.Fatalf("read back: %v", err)
		}
		if string(raw) != content {
			t.Errorf("file holds %q, want %q (no trailing newline)", raw, content)
		}
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatalf("ReadDir: %v", err)
	}
	if len(entries) != 1 || entries[0].Name() != "remote-write-url" {
		var names []string
		for _, e := range entries {
			names = append(names, e.Name())
		}
		t.Errorf("directory holds %v, want only remote-write-url (temporary files renamed or removed)", names)
	}

	if err := WriteFile(filepath.Join(dir, "missing", "remote-write-url"), dnsURL); err == nil {
		t.Error("WriteFile into a missing directory succeeded")
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 1 {
		t.Errorf("a failed write left files behind: %d entries", len(entries))
	}
}

func TestReadAddress(t *testing.T) {
	dir := t.TempDir()
	n := 0
	write := func(content string) string {
		n++
		p := filepath.Join(dir, fmt.Sprintf("address-%d", n))
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	tests := []struct {
		content  string
		wantMode string
		wantIP   string
		wantPort int32
		wantErr  bool
	}{
		{content: "http://10.96.12.34:8428/api/v1/write", wantMode: ModeService, wantIP: "10.96.12.34", wantPort: 8428},
		{content: "http://[fd00::1]:8428/api/v1/write", wantMode: ModeService, wantIP: "fd00::1", wantPort: 8428},
		{content: dnsURL, wantMode: ModeDNS, wantPort: 8428},
		{content: "https://vm.example.org/api/v1/write\n", wantMode: ModeDNS, wantPort: 443},
		{content: "", wantErr: true},
		{content: "not a url", wantErr: true},
	}
	for _, tc := range tests {
		a, err := ReadAddress(write(tc.content))
		if tc.wantErr {
			if err == nil {
				t.Errorf("ReadAddress(%q) = %+v, want an error", tc.content, a)
			}
			continue
		}
		if err != nil {
			t.Errorf("ReadAddress(%q): %v", tc.content, err)
			continue
		}
		ip := ""
		if a.Host.IsValid() {
			ip = a.Host.String()
		}
		if a.Mode != tc.wantMode || ip != tc.wantIP || a.Port != tc.wantPort {
			t.Errorf("ReadAddress(%q) = %+v, want mode %s ip %q port %d", tc.content, a, tc.wantMode, tc.wantIP, tc.wantPort)
		}
	}
	if _, err := ReadAddress(filepath.Join(dir, "absent")); err == nil {
		t.Error("ReadAddress of a missing file succeeded")
	}
}
