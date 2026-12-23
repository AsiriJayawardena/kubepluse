package main

import (
	"bytes"
	"context"
	"errors"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/kubernetes/fake"
	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	clienttesting "k8s.io/client-go/testing"

	"kubepulse.example.io/agent/internal/metrics"
)

const (
	vmURL = "http://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write"
	vmIP  = "10.96.12.34"
)

func vmService(clusterIP string, port int32) *corev1.Service {
	return &corev1.Service{
		ObjectMeta: metav1.ObjectMeta{Namespace: "kubepulse-system", Name: "kubepulse-vm"},
		Spec:       corev1.ServiceSpec{ClusterIP: clusterIP, Ports: []corev1.ServicePort{{Port: port}}},
	}
}

// withServices makes the subcommand use services (or fail with err) for the test.
func withServices(t *testing.T, services corev1client.ServicesGetter, err error) {
	t.Helper()
	old := newServicesClient
	newServicesClient = func() (corev1client.ServicesGetter, error) { return services, err }
	t.Cleanup(func() { newServicesClient = old })
}

func resolveArgs(out string, extra ...string) []string {
	return append([]string{resolveCommand,
		"--namespace=kubepulse-system", "--service=kubepulse-vm", "--url=" + vmURL, "--out=" + out}, extra...)
}

func TestResolveRemoteWrite(t *testing.T) {
	block := make(chan struct{})
	t.Cleanup(func() { close(block) })
	hanging := fake.NewClientset(vmService(vmIP, 8428))
	hanging.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		<-block
		return true, nil, errors.New("released")
	})
	forbidden := fake.NewClientset()
	forbidden.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewForbidden(schema.GroupResource{Resource: "services"}, "kubepulse-vm", errors.New("denied"))
	})

	tests := []struct {
		name       string
		services   corev1client.ServicesGetter
		clientErr  error
		extra      []string
		wantURL    string
		wantMode   string
		wantReason string
	}{
		{name: "ClusterIP", services: fake.NewClientset(vmService(vmIP, 8428)).CoreV1(),
			wantURL: "http://" + vmIP + ":8428/api/v1/write", wantMode: "service"},
		{name: "headless", services: fake.NewClientset(vmService("None", 8428)).CoreV1(),
			wantURL: vmURL, wantMode: "dns", wantReason: "headless"},
		{name: "port mismatch", services: fake.NewClientset(vmService(vmIP, 9090)).CoreV1(),
			wantURL: vmURL, wantMode: "dns", wantReason: "port_not_served"},
		{name: "missing Service", services: fake.NewClientset().CoreV1(),
			wantURL: vmURL, wantMode: "dns", wantReason: "service_not_found"},
		{name: "403", services: forbidden.CoreV1(), wantURL: vmURL, wantMode: "dns", wantReason: "forbidden"},
		{name: "timeout", services: hanging.CoreV1(), extra: []string{"--timeout=50ms"},
			wantURL: vmURL, wantMode: "dns", wantReason: "timeout"},
		{name: "not in a cluster", clientErr: rest.ErrNotInCluster, wantURL: vmURL, wantMode: "dns", wantReason: "no_api_client"},
		{name: "unknown flag", services: fake.NewClientset(vmService(vmIP, 8428)).CoreV1(), extra: []string{"--bogus"},
			wantURL: vmURL, wantMode: "dns", wantReason: "invalid_arguments"},
		{name: "timeout not positive", services: fake.NewClientset(vmService(vmIP, 8428)).CoreV1(), extra: []string{"--timeout=0s"},
			wantURL: vmURL, wantMode: "dns", wantReason: "invalid_arguments"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			withServices(t, tc.services, tc.clientErr)
			out := filepath.Join(t.TempDir(), "remote-write-url")
			var stderr bytes.Buffer
			start := time.Now()
			if code := dispatch(context.Background(), resolveArgs(out, tc.extra...), noEnv, &stderr); code != exitOK {
				t.Fatalf("exit code %d, want 0; stderr:\n%s", code, stderr.String())
			}
			if elapsed := time.Since(start); elapsed > 5*time.Second {
				t.Errorf("took %v", elapsed)
			}
			raw, err := os.ReadFile(out) //nolint:gosec // G304: the test's own temporary directory
			if err != nil {
				t.Fatalf("read %s: %v", out, err)
			}
			if string(raw) != tc.wantURL {
				t.Errorf("file holds %q, want %q (exactly, no trailing newline)", raw, tc.wantURL)
			}
			logs := stderr.String()
			if !strings.Contains(logs, `"msg":"remote-write address resolved"`) || !strings.Contains(logs, `"mode":"`+tc.wantMode+`"`) {
				t.Errorf("no resolved line with mode %s:\n%s", tc.wantMode, logs)
			}
			if tc.wantReason != "" && !strings.Contains(logs, `"reason":"`+tc.wantReason+`"`) {
				t.Errorf("no reason %s in the log:\n%s", tc.wantReason, logs)
			}
			if strings.Contains(logs, vmIP) || strings.Contains(logs, vmURL) {
				t.Errorf("the address or the URL was logged at info level:\n%s", logs)
			}
		})
	}
}

// TestResolveRemoteWritePanics: a panic anywhere in the subcommand still writes the URL as given
// and exits 0.
func TestResolveRemoteWritePanics(t *testing.T) {
	old := newServicesClient
	newServicesClient = func() (corev1client.ServicesGetter, error) { panic("client setup exploded") }
	t.Cleanup(func() { newServicesClient = old })
	out := filepath.Join(t.TempDir(), "remote-write-url")
	var stderr bytes.Buffer
	if code := dispatch(context.Background(), resolveArgs(out), noEnv, &stderr); code != exitOK {
		t.Fatalf("exit code %d, want 0", code)
	}
	if raw, err := os.ReadFile(out); err != nil || string(raw) != vmURL { //nolint:gosec // G304: the test's own temporary directory
		t.Errorf("file %q, err %v; want the URL as given", raw, err)
	}
	if !strings.Contains(stderr.String(), `"reason":"panic"`) || !strings.Contains(stderr.String(), "panicked") {
		t.Errorf("no panic logged:\n%s", stderr.String())
	}

	// A panic inside the request goroutine is recovered there.
	cs := fake.NewClientset()
	cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) { panic("boom") })
	withServices(t, cs.CoreV1(), nil)
	stderr.Reset()
	if code := dispatch(context.Background(), resolveArgs(out), noEnv, &stderr); code != exitOK {
		t.Fatalf("exit code %d, want 0", code)
	}
	if raw, _ := os.ReadFile(out); string(raw) != vmURL || !strings.Contains(stderr.String(), `"reason":"panic"`) { //nolint:gosec // G304: the test's own temporary directory
		t.Errorf("file %q; stderr:\n%s", raw, stderr.String())
	}
}

// TestResolveRemoteWriteRetries: two refused connections, then an answer, as after a node reboot
// before kube-proxy has written its rules.
func TestResolveRemoteWriteRetries(t *testing.T) {
	cs := fake.NewClientset(vmService(vmIP, 8428))
	calls := 0
	cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		calls++
		if calls <= 2 {
			return true, nil, &url.Error{Op: "Get", URL: "https://10.96.0.1:443/api", Err: &net.OpError{Op: "dial", Net: "tcp", Err: errors.New("connection refused")}}
		}
		return false, nil, nil
	})
	withServices(t, cs.CoreV1(), nil)
	out := filepath.Join(t.TempDir(), "remote-write-url")
	var stderr bytes.Buffer
	_ = dispatch(context.Background(), resolveArgs(out), noEnv, &stderr)
	if raw, _ := os.ReadFile(out); string(raw) != "http://"+vmIP+":8428/api/v1/write" { //nolint:gosec // G304: the test's own temporary directory
		t.Errorf("file %q after the retries; stderr:\n%s", raw, stderr.String())
	}
	if !strings.Contains(stderr.String(), `"attempts":3`) {
		t.Errorf("attempts not logged as 3:\n%s", stderr.String())
	}
}

// TestResolveRemoteWriteKeepsOtherURLs: https and hosts that do not name the Service keep the URL
// without an API call.
func TestResolveRemoteWriteKeepsOtherURLs(t *testing.T) {
	cs := fake.NewClientset(vmService(vmIP, 8428))
	withServices(t, cs.CoreV1(), nil)
	for u, reason := range map[string]string{
		"https://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write": "tls",
		"http://prometheus.monitoring.svc:9090/api/v1/write":          "host_mismatch",
	} {
		out := filepath.Join(t.TempDir(), "remote-write-url")
		var stderr bytes.Buffer
		args := []string{resolveCommand, "--namespace=kubepulse-system", "--service=kubepulse-vm", "--url=" + u, "--out=" + out}
		_ = dispatch(context.Background(), args, noEnv, &stderr)
		if raw, _ := os.ReadFile(out); string(raw) != u || !strings.Contains(stderr.String(), `"reason":"`+reason+`"`) { //nolint:gosec // G304: the test's own temporary directory
			t.Errorf("%s: file %q; stderr:\n%s", u, raw, stderr.String())
		}
	}
	if n := len(cs.Actions()); n != 0 {
		t.Errorf("%d API requests, want none", n)
	}
}

// TestResolveRemoteWriteDebugLogsTheAddress: the ClusterIP is logged only at debug level.
func TestResolveRemoteWriteDebugLogsTheAddress(t *testing.T) {
	withServices(t, fake.NewClientset(vmService(vmIP, 8428)).CoreV1(), nil)
	var stderr bytes.Buffer
	out := filepath.Join(t.TempDir(), "remote-write-url")
	_ = dispatch(context.Background(), resolveArgs(out, "--log-level=debug"), noEnv, &stderr)
	if !strings.Contains(stderr.String(), `"cluster_ip":"`+vmIP+`"`) || !strings.Contains(stderr.String(), `"level":"DEBUG"`) {
		t.Errorf("no debug line with the address:\n%s", stderr.String())
	}
}

// TestResolveRemoteWriteOverwrites: a second run (the pod sandbox recreated) replaces the file.
func TestResolveRemoteWriteOverwrites(t *testing.T) {
	out := filepath.Join(t.TempDir(), "remote-write-url")
	withServices(t, fake.NewClientset(vmService(vmIP, 8428)).CoreV1(), nil)
	_ = dispatch(context.Background(), resolveArgs(out), noEnv, &bytes.Buffer{})
	withServices(t, fake.NewClientset(vmService("10.96.99.1", 8428)).CoreV1(), nil)
	_ = dispatch(context.Background(), resolveArgs(out), noEnv, &bytes.Buffer{})
	if raw, _ := os.ReadFile(out); string(raw) != "http://10.96.99.1:8428/api/v1/write" { //nolint:gosec // G304: the test's own temporary directory
		t.Errorf("file holds %q after the second run", raw)
	}
	entries, _ := os.ReadDir(filepath.Dir(out))
	if len(entries) != 1 {
		t.Errorf("%d entries in the directory, want only the file", len(entries))
	}
}

func TestResolveRemoteWriteNothingToWrite(t *testing.T) {
	withServices(t, fake.NewClientset(vmService(vmIP, 8428)).CoreV1(), nil)
	dir := t.TempDir()
	tests := map[string][]string{
		"no --out":          {resolveCommand, "--namespace=kubepulse-system", "--service=kubepulse-vm", "--url=" + vmURL},
		"no --url":          {resolveCommand, "--namespace=kubepulse-system", "--service=kubepulse-vm", "--out=" + filepath.Join(dir, "a")},
		"unwritable --out":  resolveArgs(filepath.Join(dir, "missing", "remote-write-url")),
		"positional extras": append(resolveArgs(filepath.Join(dir, "b")), "extra"),
	}
	for name, args := range tests {
		t.Run(name, func(t *testing.T) {
			var stderr bytes.Buffer
			if code := dispatch(context.Background(), args, noEnv, &stderr); code != exitOK {
				t.Fatalf("exit code %d, want 0", code)
			}
			if !strings.Contains(stderr.String(), `"level":"ERROR"`) {
				t.Errorf("no error logged:\n%s", stderr.String())
			}
		})
	}
	if _, err := os.Stat(filepath.Join(dir, "a")); err == nil {
		t.Error("a file was written without --url")
	}
	// Invalid arguments with --url and --out known still write the URL as given.
	if raw, err := os.ReadFile(filepath.Join(dir, "b")); err != nil || string(raw) != vmURL { //nolint:gosec // G304: the test's own temporary directory
		t.Errorf("with a positional extra: file %q, err %v; want the URL as given", raw, err)
	}
}

func TestResolveRemoteWriteHelp(t *testing.T) {
	var stderr bytes.Buffer
	if code := dispatch(context.Background(), []string{resolveCommand, "-h"}, noEnv, &stderr); code != exitOK {
		t.Fatalf("exit code %d", code)
	}
	if !strings.Contains(stderr.String(), "Usage: kubepulse-agent resolve-remote-write") {
		t.Errorf("no usage:\n%s", stderr.String())
	}
}

// TestDispatchKeepsTheDefaultRun: without the subcommand the agent's own configuration is parsed,
// as before.
func TestDispatchKeepsTheDefaultRun(t *testing.T) {
	called := false
	old := newServicesClient
	newServicesClient = func() (corev1client.ServicesGetter, error) { called = true; return nil, rest.ErrNotInCluster }
	t.Cleanup(func() { newServicesClient = old })
	var stderr bytes.Buffer
	if code := dispatch(context.Background(), []string{"-h"}, noEnv, &stderr); code != exitOK || !strings.Contains(stderr.String(), "Usage of kubepulse-agent:") {
		t.Errorf("-h: code %d, stderr:\n%s", code, stderr.String())
	}
	stderr.Reset()
	if code := dispatch(context.Background(), nil, noEnv, &stderr); code != exitUsage || !strings.Contains(stderr.String(), "node name is required") {
		t.Errorf("no arguments: code %d, stderr:\n%s", code, stderr.String())
	}
	stderr.Reset()
	// The subcommand name is only recognised first; elsewhere it is an unexpected argument.
	if code := dispatch(context.Background(), []string{"--node-name=worker-1", resolveCommand}, noEnv, &stderr); code != exitUsage ||
		!strings.Contains(stderr.String(), "unexpected arguments") {
		t.Errorf("subcommand not first: code %d, stderr:\n%s", code, stderr.String())
	}
	if called {
		t.Error("the default run built the subcommand's client")
	}
}

// TestStoreAddressWiring: the address file and Service reach the watcher, its sub-system and
// /metrics; without the file nothing is built.
func TestStoreAddressWiring(t *testing.T) {
	clients, cs := fakeClients()
	if err := cs.Tracker().Add(vmService(vmIP, 8428)); err != nil {
		t.Fatal(err)
	}
	a := newAgent(testConfig(), clients, discard())
	if a.storeAddr != nil {
		t.Fatal("store-address watcher built without KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE")
	}

	file := filepath.Join(t.TempDir(), "remote-write-url")
	if err := os.WriteFile(file, []byte("http://"+vmIP+":8428/api/v1/write"), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg := testConfig()
	cfg.RemoteWriteAddressFile = file
	a = newAgent(cfg, clients, discard())
	if a.storeAddr == nil || a.storeAddr.Checks() {
		t.Fatal("with the file only: want the watcher without checks")
	}
	for _, s := range a.subsystems() {
		if s.name == "store-address" {
			t.Error("store-address runs without a Service to check")
		}
	}

	cfg.RemoteWriteService = "kubepulse-system/kubepulse-vm"
	a = newAgent(cfg, clients, discard())
	var names []string
	for _, s := range a.subsystems() {
		names = append(names, s.name)
	}
	if got := strings.Join(names, ","); got != "heartbeat,facts,window,report,peers,peers-zones,peers-push,probes,store-address" {
		t.Errorf("sub-systems = %s", got)
	}
	var b strings.Builder
	if err := metrics.WriteText(&b, a.gather()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	for _, want := range []string{
		`kubepulse_agent_remote_write_address{node="worker-1",mode="service"} 1`,
		`kubepulse_agent_remote_write_address{node="worker-1",mode="dns"} 0`,
		`kubepulse_agent_remote_write_address_stale{node="worker-1"} 0`,
	} {
		if !strings.Contains(b.String(), want+"\n") {
			t.Errorf("exposition lacks %q", want)
		}
	}
}

func noEnv(string) string { return "" }
