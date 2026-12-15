package peers

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"net/netip"
	"sync/atomic"
	"syscall"
)

// dialFunc is the signature of net.Dialer.DialContext.
type dialFunc func(ctx context.Context, network, addr string) (net.Conn, error)

// sourceDialer dials with a fixed local address. On hostNetwork the kernel would pick the
// pod-network gateway address as the source of a connection to the local canary's pod IP, and the
// canary only accepts PUT /peers from the node's IP. When the node IP cannot be bound (the
// address is not on any local interface), it falls back to the default dial, logs once and counts
// every fallback, so the push still goes out and the canary's answer says what is wrong.
type sourceDialer struct {
	bound, plain dialFunc
	logger       *slog.Logger
	fallbacks    atomic.Uint64
	logged       atomic.Bool
}

// newSourceDialer returns a dialer bound to src. An invalid src gives the plain dialer.
func newSourceDialer(src netip.Addr, logger *slog.Logger) *sourceDialer {
	plain := (&net.Dialer{Timeout: pushTimeout}).DialContext
	d := &sourceDialer{plain: plain, logger: logger}
	if src.IsValid() {
		bound := &net.Dialer{Timeout: pushTimeout, LocalAddr: &net.TCPAddr{IP: src.AsSlice()}}
		d.bound = bound.DialContext
	}
	return d
}

// DialContext implements the Transport's DialContext.
func (d *sourceDialer) DialContext(ctx context.Context, network, addr string) (net.Conn, error) {
	if d.bound == nil {
		return d.plain(ctx, network, addr)
	}
	conn, err := d.bound(ctx, network, addr)
	if err == nil || !isBindError(err) {
		return conn, err
	}
	d.fallbacks.Add(1)
	if d.logged.CompareAndSwap(false, true) {
		d.logger.Warn("cannot use the node IP as the source of PUT /peers; using the default source address",
			"err", err)
	}
	return d.plain(ctx, network, addr)
}

// wsaeaddrnotavail is Windows' WSAEADDRNOTAVAIL, which differs from syscall.EADDRNOTAVAIL there.
const wsaeaddrnotavail = syscall.Errno(10049)

// isBindError reports whether err says the local address cannot be assigned.
func isBindError(err error) bool {
	if errors.Is(err, syscall.EADDRNOTAVAIL) {
		return true
	}
	var en syscall.Errno
	return errors.As(err, &en) && en == wsaeaddrnotavail
}
