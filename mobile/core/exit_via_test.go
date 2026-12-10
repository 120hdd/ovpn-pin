package core

import (
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// wayTo is a Way that records what it was asked for and hands back one end
// of a pipe, with early bytes if it has any.
type wayTo struct {
	asked string
	far   chan net.Conn
	early []byte
	err   error
}

func (w *wayTo) Open(target string, _ time.Duration) (net.Conn, []byte, error) {
	w.asked = target
	if w.err != nil {
		return nil, nil, w.err
	}
	near, far := net.Pipe()
	w.far <- far
	return near, w.early, nil
}

// With Via set, nothing is dialled straight: the relay server is asked for
// the exit's own address and port, and the TLS runs over what it answers.
func TestExitThroughViaAsksForTheExit(t *testing.T) {
	w := &wayTo{early: []byte("\x16\x03"), far: make(chan net.Conn, 1)}
	e := NewExit("203.0.113.7", "de-fra.prod.surfshark.com", "u", "p")
	e.Via = w

	got := make(chan []byte, 1)
	go func() {
		// Stand in for the exit: read the ClientHello, then hang up.
		far := <-w.far
		buf := make([]byte, 5)
		io.ReadFull(far, buf)
		got <- buf
		far.Close()
	}()
	if _, err := e.Dial(2 * time.Second); err == nil {
		t.Fatal("a hang-up was taken for a handshake")
	}
	if w.asked != "203.0.113.7:443" {
		t.Fatalf("the relay was asked for %q", w.asked)
	}
	if hello := <-got; hello[0] != 0x16 {
		t.Fatalf("what reached the exit was not a TLS handshake: % x", hello)
	}
}

func TestExitThroughViaSaysWhoFailed(t *testing.T) {
	e := NewExit("203.0.113.7", "x", "u", "p")
	e.Via = &wayTo{err: errors.New("the server closed the connection")}
	_, err := e.Dial(time.Second)
	if err == nil || !strings.Contains(err.Error(), "your relay server did not open the way to 203.0.113.7") {
		t.Fatalf("said %v", err)
	}
}

// Bytes the relay read past its own answer are the exit's, and come first.
func TestEarlyBytesComeFirst(t *testing.T) {
	near, far := net.Pipe()
	c := &earlyConn{Conn: near, early: []byte("ab")}
	go func() { far.Write([]byte("cd")); far.Close() }()
	all, _ := io.ReadAll(c)
	if string(all) != "abcd" {
		t.Fatalf("read %q", all)
	}
}

// End to end, offline: a real Shadowsocks server in a process of its own
// (the relay), and a TLS server standing in for the exit. The exit's
// certificate is a test one no system root vouches for, so the dial ends in
// the certificate check - which it can only reach if the handshake went the
// whole way through the relay and back.
func TestExitThroughShadowsocksReachesTheExit(t *testing.T) {
	host, port := ssServer(t, "chacha20-ietf-poly1305", "correct horse")
	var seen int32
	exit := httptest.NewUnstartedServer(http.NotFoundHandler())
	exit.Config.ConnState = func(_ net.Conn, s http.ConnState) {
		if s == http.StateNew {
			atomic.AddInt32(&seen, 1)
		}
	}
	exit.StartTLS()
	t.Cleanup(exit.Close)
	ehost, eport, _ := net.SplitHostPort(strings.TrimPrefix(exit.URL, "https://"))
	ep, _ := strconv.Atoi(eport)

	e := NewExit(ehost, "example.com", "u", "p")
	e.Port = ep
	e.Via = NewShadowsocksServer(host, port, "chacha20-ietf-poly1305", "correct horse")
	_, err := e.Dial(5 * time.Second)
	if err == nil {
		t.Fatal("a test certificate passed the check")
	}
	if errors.Is(err, ErrFiltered) || strings.Contains(err.Error(), "relay server") {
		t.Fatalf("the handshake did not get through the relay: %v", err)
	}
	if atomic.LoadInt32(&seen) == 0 {
		t.Fatal("the exit never saw a connection")
	}
	t.Logf("ended where it should, in the certificate check: %v", err)
}
