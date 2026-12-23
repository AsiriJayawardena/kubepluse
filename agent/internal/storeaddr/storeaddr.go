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
	ReasonTLS              = "tls"
	ReasonHostMismatch     = "host_mismatch"
	ReasonNoClient         = "no_api_client"
	ReasonNotFound         = "service_not_found"
	ReasonForbidden        = "forbidden"
	ReasonUnauthorized     = "unauthorized"
	ReasonTimeout          = "timeout"
	ReasonUnreachable      = "unreachable"
	ReasonThrottled        = "throttled"
	ReasonServerError      = "server_error"
	ReasonCanceled         = "canceled"
	ReasonPanic            = "panic"
	ReasonAPIError         = "api_error"
	ReasonExternalName     = "external_name"
	ReasonHeadless         = "headless"
	ReasonNoClusterIP      = "no_cluster_ip"
	ReasonPortNotServed    = "port_not_served"
)

// DefaultTimeout bounds one Service lookup, retries included.
const DefaultTimeout = 10 * time.Second

// Backoff between attempts after a transient error: retryBase, doubling, at most retryMax. Tests
// shorten them.
var (
	retryBase = 250 * time.Millisecond
	retryMax  = 2 * time.Second
)

// errPanic marks a request that panicked; it is recovered and never retried.
var errPanic = errors.New("the Service request panicked")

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
	// Attempts is the number of Service requests made (0 when none was needed).
	Attempts int
}

// Resolve returns the remote-write URL for rawURL (surrounding white space removed): with its host
// replaced by the ClusterIP of the Service namespace/name when
//   - the URL is plain http (https keeps the name its certificate is checked against: tls),
//   - its host names that Service, <name>.<namespace>.svc optionally followed by a cluster domain,
//     as core's rule (otherwise host_mismatch), and
//   - the Service is not ExternalName, has a ClusterIP address and serves the URL's port (explicit,
//     else 80) over TCP.
//
// Otherwise rawURL with the reason. Transient lookup errors (timeouts, network errors, 429, 5xx) are
// retried until ctx ends; a request that does not return is abandoned when ctx is done.
func Resolve(ctx context.Context, services corev1client.ServicesGetter, namespace, name, rawURL string) Result {
	raw := strings.TrimSpace(rawURL)
	dns := func(reason string) Result { return Result{URL: raw, Mode: ModeDNS, Reason: reason} }
	u, port, err := parseURL(raw)
	if err != nil {
		return dns(ReasonInvalidURL)
	}
	if reason := precheck(u, namespace, name); reason != "" {
		return dns(reason)
	}
	if services == nil {
		return dns(ReasonNoClient)
	}
	svc, attempts, err := lookup(ctx, services, namespace, name)
	if err != nil {
		r := dns(reasonOf(err))
		r.Attempts = attempts
		return r
	}
	addr, reason := serviceAddress(svc, port)
	if reason != "" {
		r := dns(reason)
		r.Attempts = attempts
		return r
	}
	return Result{URL: withHost(u, addr), Mode: ModeService, ClusterIP: addr, Attempts: attempts}
}

// precheck returns why u may not be rewritten to the ClusterIP of Service namespace/name, or "".
func precheck(u *url.URL, namespace, name string) string {
	if u.Scheme == "https" {
		return ReasonTLS
	}
	ns, svc, ok := serviceOf(u.Hostname())
	if !ok || ns != namespace || svc != name {
		return ReasonHostMismatch
	}
	return ""
}

// serviceOf returns the Service a host names: <name>.<namespace>.svc, optionally followed by a
// cluster domain (core's service_of in service/storeaddress.py).
func serviceOf(host string) (namespace, name string, ok bool) {
	labels := strings.Split(strings.TrimSuffix(strings.ToLower(host), "."), ".")
	if len(labels) >= 3 && labels[2] == "svc" && labels[0] != "" && labels[1] != "" {
		return labels[1], labels[0], true
	}
	return "", "", false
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

// lookup gets the Service, retrying transient errors (transient) after retryBase, doubling up to
// retryMax, until ctx ends. An answer, or any other error, is final. It returns the number of
// attempts. When ctx ends after a request has returned a transient error, the error is that one
// (what the API path said), not the deadline; a first request cut off by the deadline is a timeout.
//
// Why retry: after a node reboot the init container can run before kube-proxy has written the
// rules for the kubernetes Service, so the first requests are refused or time out.
func lookup(ctx context.Context, services corev1client.ServicesGetter, namespace, name string) (*corev1.Service, int, error) {
	var last error
	for attempt := 1; ; attempt++ {
		if last != nil && ctx.Err() != nil { // the deadline passed during the backoff
			return nil, attempt - 1, last
		}
		svc, err := getService(ctx, services, namespace, name)
		if err != nil && last != nil && ctx.Err() != nil {
			return nil, attempt, last // cut off by the deadline
		}
		if err == nil || !transient(err) || ctx.Err() != nil {
			return svc, attempt, err
		}
		last = err
		t := time.NewTimer(backoff(attempt))
		select {
		case <-ctx.Done():
			t.Stop()
			return nil, attempt, last
		case <-t.C:
		}
	}
}

// backoff is the wait after the attempt-th failed request (1-based).
func backoff(attempt int) time.Duration {
	d := retryBase
	for i := 1; i < attempt && d < retryMax; i++ {
		d *= 2
	}
	return min(d, retryMax)
}

// transient reports whether a request may succeed if repeated: a timeout, a network error, 429 or
// a 5xx answer. Not found, forbidden, unauthorized, other 4xx answers, a panic and a canceled
// context are final, as is every answer about the Service itself (headless, ExternalName, ports).
func transient(err error) bool {
	var status apierrors.APIStatus
	var netErr net.Error
	switch {
	case errors.Is(err, errPanic), errors.Is(err, context.Canceled):
		return false
	case errors.Is(err, context.DeadlineExceeded),
		apierrors.IsTimeout(err), apierrors.IsServerTimeout(err), apierrors.IsTooManyRequests(err):
		return true
	case errors.As(err, &status):
		return status.Status().Code >= 500
	case errors.As(err, &netErr): // *url.Error and *net.OpError: refused, reset, unreachable, timeouts
		return true
	default:
		return false
	}
}

// getService reads the Service from the API server's watch cache (resourceVersion 0). It returns
// ctx's error when ctx ends first, also if the request itself never returns. A panic in the request
// is recovered (the watcher runs in the agent process, where it would otherwise end the agent).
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
		defer func() {
			if r := recover(); r != nil {
				ch <- answer{err: fmt.Errorf("%w: %v", errPanic, r)}
			}
		}()
		svc, err := services.Services(namespace).Get(ctx, name, metav1.GetOptions{ResourceVersion: "0"})
		if err == nil && svc == nil {
			err = errors.New("empty answer")
		}
		ch <- answer{svc, err}
	}()
	select {
	case a := <-ch:
		return a.svc, a.err
	case <-ctx.Done():
		select { // an answer that arrived with the deadline wins
		case a := <-ch:
			return a.svc, a.err
		default:
			return nil, ctx.Err()
		}
	}
}

// reasonOf maps a lookup error to its reason.
func reasonOf(err error) string {
	var status apierrors.APIStatus
	var netErr net.Error
	switch {
	case errors.Is(err, errPanic):
		return ReasonPanic
	case errors.Is(err, context.DeadlineExceeded), apierrors.IsTimeout(err), apierrors.IsServerTimeout(err):
		return ReasonTimeout
	case errors.Is(err, context.Canceled):
		return ReasonCanceled
	case apierrors.IsNotFound(err):
		return ReasonNotFound
	case apierrors.IsForbidden(err):
		return ReasonForbidden
	case apierrors.IsUnauthorized(err):
		return ReasonUnauthorized
	case apierrors.IsTooManyRequests(err):
		return ReasonThrottled
	case errors.As(err, &status) && status.Status().Code >= 500:
		return ReasonServerError
	case errors.As(err, &netErr):
		if netErr.Timeout() {
			return ReasonTimeout
		}
		return ReasonUnreachable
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
	// url is the parsed URL; never logged.
	url *url.URL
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
	a := Address{Mode: ModeDNS, Port: port, url: u}
	if ip, err := netip.ParseAddr(u.Hostname()); err == nil {
		a.Mode, a.Host = ModeService, ip.Unmap()
	}
	return a, nil
}
