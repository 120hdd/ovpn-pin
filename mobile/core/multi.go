package core

import (
	"context"
	"net"
	"strconv"
	"time"
)

// Multi connection: several exits at once, each on a port of its own on the
// phone, with nothing routed into any of them. A browser or a download
// manager on the same phone is told 127.0.0.1:<port> and goes out through
// that exit; everything else is left where it was. The desktop's app/multi.py
// is the same idea with a worker process per port; here it is a LANProxy per
// port with one exit behind it instead of the tunnel.

// exitBackend is a LANBackend that is one exit and nothing else: no split
// tunnelling (nothing it carries was routed to it by accident), no health
// bookkeeping, no host list.
type exitBackend struct{ e *Exit }

// NewExitBackend serves connections through e alone.
func NewExitBackend(e *Exit) LANBackend { return exitBackend{e} }

func (b exitBackend) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	return b.e.Open(target, timeout)
}

func (exitBackend) Straight(string) bool { return false }

func (exitBackend) DialStraight(ctx context.Context, target string, timeout time.Duration) (net.Conn, error) {
	d := net.Dialer{Timeout: timeout, Control: dialControl}
	return d.DialContext(ctx, "tcp", target)
}

func (exitBackend) Hosts() *Hosts { return nil }

// ListenLoopback is the listener a Multi connection port serves on: this
// phone's own apps, and nothing on the network around it.
func ListenLoopback(port int) (net.Listener, error) {
	return net.Listen("tcp4", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
}

// NewPortProxy is the proxy one Multi connection port runs: e behind it, and
// only this phone's own apps in front. The share's source filter lets in the
// network around the phone and not the phone itself; this is the other way
// round, so a stranger on the same Wi-Fi gets nothing even if the listener
// were ever opened wider than the loopback.
func NewPortProxy(e *Exit) *LANProxy {
	p := NewLANProxy(NewExitBackend(e), "")
	p.allow = func(ip net.IP) bool { return ip.IsLoopback() }
	return p
}
