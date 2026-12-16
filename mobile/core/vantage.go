package core

import (
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Where the exits are judged from.
//
// Straight, it is this line: a ping is a TCP connection from the phone, and
// what the reach store says is what the phone's own line found. With the
// user's relay server in use (server + exit), it is the server: the server is
// what dials the exit, so whether this line reaches an exit says nothing about
// whether the connection will - and the other way round, an exit filtered
// here is often fine from there. The desktop's engine.vantage, ported.
//
// Two things change with it. The reach store is a file of its own per
// vantage, reach-relay-<host>.json beside reach.json, so a run from the
// server never overwrites what this line found (and the list reads the one
// that matches how it will connect). And a run's ping, handshake and sign-in
// are dialled through the way that leaves at the server.
var vantage struct {
	mu   sync.Mutex
	name string
	via  Way
}

// SetVantage sets both; "" and nil go back to this line.
func SetVantage(name string, via Way) {
	vantage.mu.Lock()
	defer vantage.mu.Unlock()
	vantage.name = cleanVantage(name)
	vantage.via = via
	if vantage.name == "" {
		vantage.via = nil
	}
}

// VantageName is the vantage now: "" for this line.
func VantageName() string {
	vantage.mu.Lock()
	defer vantage.mu.Unlock()
	return vantage.name
}

// reachVia is the way a reach run dials through: nil for straight.
func reachVia() Way {
	vantage.mu.Lock()
	defer vantage.mu.Unlock()
	return vantage.via
}

// A name that can sit in a file name: the server's host, as the desktop has
// it (engine.reach_path).
func cleanVantage(name string) string {
	var b strings.Builder
	for _, r := range strings.TrimSpace(name) {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9',
			r == '.', r == '-', r == '_':
			b.WriteRune(r)
		default:
			b.WriteRune('_')
		}
	}
	return b.String()
}

// ReachHerePath is this line's store, whatever the vantage: what the dead
// exits sheet goes by, because an exit is removed for what the phone found.
func ReachHerePath() string { return filepath.Join(StateDir(), "reach.json") }

// LoadReachHere is this line's records, whatever the vantage.
func LoadReachHere() map[string]ReachRec { return loadReachAt(ReachHerePath()) }

// helloThrough is the ping, through the server: the time to the exit's TLS
// answer. A tunnel's own opening says nothing - Shadowsocks has no answer at
// all, and a CONNECT's 200 comes from the proxy before the exit is reached -
// so the first thing that can only have come from the exit is its hello. As
// engine.tcp_ping does through a via.
func helloThrough(via Way, addr string, timeout time.Duration) error {
	conn, early, err := via.Open(net.JoinHostPort(addr, "443"), timeout)
	if err != nil {
		return fmt.Errorf("your relay did not open the way: %w", err)
	}
	if len(early) > 0 {
		conn = &earlyConn{Conn: conn, early: early}
	}
	c := tls.Client(conn, &tls.Config{InsecureSkipVerify: true})
	_ = c.SetDeadline(time.Now().Add(timeout))
	err = c.Handshake()
	c.Close()
	return atServer(err)
}

// atServer words what failed past the server as the server's: an exit that
// does not answer it is closed or timed out at the far end of the relay, and
// "filtered here" would blame this line for it.
func atServer(err error) error {
	if err == nil {
		return nil
	}
	var ne net.Error
	switch {
	case errors.Is(err, ErrFiltered), errors.As(err, &ne) && ne.Timeout():
		return errors.New("filtered at your server - no answer from it")
	case errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF), errors.Is(err, io.ErrClosedPipe),
		errors.Is(err, net.ErrClosed),
		errors.Is(err, syscall.ECONNRESET), strings.Contains(err.Error(), "connection reset"):
		return errors.New("your server could not reach it")
	}
	return err
}
