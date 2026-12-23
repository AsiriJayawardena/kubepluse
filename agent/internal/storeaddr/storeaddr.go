// Package storeaddr gives the otelcol sidecar a remote-write address that does not need cluster
// DNS (docs/specs/agent-protocol.md, Channels, "Remote-write address"; docs/specs/config.md,
// "Reaching the metrics store").
//
// The init container store-endpoint runs `kubepulse-agent resolve-remote-write` once per pod
// start. Resolve reads the bundled store's Service through the API server, which the pod reaches
// at KUBERNETES_SERVICE_HOST (an address), and returns the remote-write URL with its host replaced
// by the Service's ClusterIP; WriteFile puts it where otelcol reads it as ${file:...}. Any problem
// keeps the DNS URL. In the agent's main process, Watcher exports how the file addresses the store
// and checks every 10 minutes that the Service still matches it.
//
// Why: in scenario S5 (CoreDNS broken, kind, 2026-12-23) the sidecar failed with "no such host"
// once its connections closed and queued for the whole outage.
//
// No address is logged above debug level, and the URL is never logged.
package storeaddr

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"
)

// How the remote-write URL addresses the store: the label values of
// kubepulse_agent_remote_write_address.
const (
	ModeService = "service"
	ModeDNS     = "dns"
)

// Why the DNS URL was kept. A fixed set: they are log field values.
const (
	ReasonInvalidURL       = "invalid_url"
	ReasonInvalidArguments = "invalid_arguments"
	ReasonNoClient         = "no_api_client"
	ReasonNotFound         = "service_not_found"
	ReasonForbidden        = "forbidden"
	ReasonUnauthorized     = "unauthorized"
	ReasonTimeout          = "timeout"
	ReasonCanceled         = "canceled"
	ReasonAPIError         = "api_error"
	ReasonExternalName     = "external_name"
	ReasonHeadless         = "headless"
	ReasonNoClusterIP      = "no_cluster_ip"
	ReasonPortNotServed    = "port_not_served"
)

// DefaultTimeout bounds one Service lookup.
const DefaultTimeout = 10 * time.Second

// Result is what the init container writes.
type Result struct {
	// URL is the remote-write URL to write: by ClusterIP in service mode, as given in dns mode.
	URL string
	// Mode is ModeService or ModeDNS.
	Mode string
	// Reason says why the DNS URL was kept; empty in service mode.
	Reason string
	// ClusterIP is the address used in service mode, for debug logging only.
	ClusterIP netip.Addr
}

// Resolve returns the remote-write URL for rawURL (surrounding white space removed): with its host
// replaced by the ClusterIP of the Service namespace/name when that Service is not ExternalName,
// has a ClusterIP address and serves the URL's port (explicit, else 80 for http and 443 for https)
// over TCP; otherwise rawURL with the reason. ctx bounds the lookup, and a request that does not
// return is abandoned when ctx is done.
func Resolve(ctx context.Context, services corev1client.ServicesGetter, namespace, name, rawURL string) Result {
	raw := strings.TrimSpace(rawURL)
	dns := func(reason string) Result { return Result{URL: raw, Mode: ModeDNS, Reason: reason} }
	u, port, err := parseURL(raw)
	if err != nil {
		return dns(ReasonInvalidURL)
	}
	if services == nil {
		return dns(ReasonNoClient)
	}
	svc, err := getService(ctx, services, namespace, name)
	if err != nil {
		return dns(reasonOf(err))
	}
	addr, reason := serviceAddress(svc, port)
	if reason != "" {
		return dns(reason)
	}
	return Result{URL: withHost(u, addr), Mode: ModeService, ClusterIP: addr}
}

// parseURL parses an http or https URL with a host and returns it with its port. Its errors never
// quote the URL (url.Parse's do), so they can be logged.
func parseURL(raw string) (*url.URL, int32, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, 0, errors.New("not a URL")
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, 0, fmt.Errorf("scheme %q is not http or https", u.Scheme)
	}
	if u.Hostname() == "" {
		return nil, 0, errors.New("no host")
	}
	p := u.Port()
	switch {
	case p != "":
	case u.Scheme == "https":
		p = "443"
	default:
		p = "80"
	}
	n, err := strconv.ParseUint(p, 10, 16)
	if err != nil || n == 0 {
		return nil, 0, fmt.Errorf("port %q is not 1-65535", p)
	}
	return u, int32(n), nil
}

// withHost returns u with its host replaced by addr, keeping the port when u has one.
func withHost(u *url.URL, addr netip.Addr) string {
	c := *u
	host := addr.String()
	switch {
	case u.Port() != "":
		c.Host = net.JoinHostPort(host, u.Port())
	case addr.Is6():
		c.Host = "[" + host + "]"
	default:
		c.Host = host
	}
	return c.String()
}

// serviceAddress returns the Service's ClusterIP when it serves port over TCP, else the reason.
func serviceAddress(svc *corev1.Service, port int32) (netip.Addr, string) {
	if svc.Spec.Type == corev1.ServiceTypeExternalName {
		return netip.Addr{}, ReasonExternalName
	}
	if svc.Spec.ClusterIP == corev1.ClusterIPNone {
		return netip.Addr{}, ReasonHeadless
	}
	addr, err := netip.ParseAddr(svc.Spec.ClusterIP)
	if err != nil || addr.Zone() != "" || addr.IsUnspecified() {
		return netip.Addr{}, ReasonNoClusterIP
	}
	for _, p := range svc.Spec.Ports {
		if p.Port == port && (p.Protocol == "" || p.Protocol == corev1.ProtocolTCP) {
			return addr.Unmap(), ""
		}
	}
	return netip.Addr{}, ReasonPortNotServed
}

// getService reads the Service from the API server's watch cache (resourceVersion 0). It returns
// ctx's error when ctx ends first, also if the request itself never returns.
func getService(ctx context.Context, services corev1client.ServicesGetter, namespace, name string) (*corev1.Service, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	type answer struct {
		svc *corev1.Service
		err error
	}
	ch := make(chan answer, 1) // buffered: an abandoned request never blocks its goroutine
	go func() {
		svc, err := services.Services(namespace).Get(ctx, name, metav1.GetOptions{ResourceVersion: "0"})
		ch <- answer{svc, err}
	}()
	select {
	case a := <-ch:
		return a.svc, a.err
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// reasonOf maps a lookup error to its reason.
func reasonOf(err error) string {
	var netErr net.Error
	switch {
	case errors.Is(err, context.DeadlineExceeded), apierrors.IsTimeout(err), apierrors.IsServerTimeout(err),
		errors.As(err, &netErr) && netErr.Timeout():
		return ReasonTimeout
	case errors.Is(err, context.Canceled):
		return ReasonCanceled
	case apierrors.IsNotFound(err):
		return ReasonNotFound
	case apierrors.IsForbidden(err):
		return ReasonForbidden
	case apierrors.IsUnauthorized(err):
		return ReasonUnauthorized
	default:
		return ReasonAPIError
	}
}

// WriteFile writes content to path, exactly (nothing appended, so no trailing newline): first to
// a temporary file in the same directory, then renamed over path, so a reader sees either the
// whole content or what was there before. A failed write removes the temporary file.
func WriteFile(path, content string) (err error) {
	f, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".tmp-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer func() {
		if err != nil {
			_ = os.Remove(tmp)
		}
	}()
	if _, err = f.WriteString(content); err != nil {
		_ = f.Close()
		return err
	}
	// Readable by the otelcol container whatever user it runs as; the URL is not a secret.
	if err = f.Chmod(0o644); err != nil {
		_ = f.Close()
		return err
	}
	if err = f.Sync(); err != nil {
		_ = f.Close()
		return err
	}
	if err = f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// Address is what a remote-write address file holds.
type Address struct {
	// Mode is ModeService when the URL's host is an IP address, else ModeDNS.
	Mode string
	// Host is the address in service mode; invalid in dns mode.
	Host netip.Addr
	// Port is the URL's port (explicit, else the scheme's default).
	Port int32
}

// ReadAddress reads and parses the address file at path.
func ReadAddress(path string) (Address, error) {
	raw, err := os.ReadFile(path) //nolint:gosec // G304: the path is the agent's own configuration
	if err != nil {
		return Address{}, err
	}
	u, port, err := parseURL(strings.TrimSpace(string(raw)))
	if err != nil {
		return Address{}, fmt.Errorf("not a remote-write URL: %w", err)
	}
	a := Address{Mode: ModeDNS, Port: port}
	if ip, err := netip.ParseAddr(u.Hostname()); err == nil {
		a.Mode, a.Host = ModeService, ip.Unmap()
	}
	return a, nil
}
