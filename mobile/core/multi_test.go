package core

import (
	"net"
	"strings"
	"testing"
)

// A Multi connection port listens on the loopback and nothing else.
func TestListenLoopbackIsLoopbackOnly(t *testing.T) {
	ln, err := ListenLoopback(0)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	host, _, _ := net.SplitHostPort(ln.Addr().String())
	if host != "127.0.0.1" {
		t.Fatalf("listening on %s, want 127.0.0.1", host)
	}
}

// The backend is the exit and nothing else: nothing goes around it.
func TestExitBackendSendsNothingStraight(t *testing.T) {
	b := NewExitBackend(NewExit("192.0.2.1", "x.example", "u", "p"))
	if b.Straight("aparat.com") || b.Straight("10.0.0.1") {
		t.Fatal("an exit backend sent a destination around its exit")
	}
	if b.Hosts() != nil {
		t.Fatal("an exit backend has no host list")
	}
}

// A proxy over it answers on its port; a dead exit is a refused CONNECT, not a hang.
func TestPortProxyOverAnUnreachableExit(t *testing.T) {
	ln, err := ListenLoopback(0)
	if err != nil {
		t.Fatal(err)
	}
	p := NewPortProxy(NewExit("127.0.0.1", "x.example", "u", "p"))
	if err := p.Serve(ln); err != nil {
		t.Fatal(err)
	}
	defer p.Close()
	c, err := net.Dial("tcp", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.Write([]byte("CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"))
	buf := make([]byte, 64)
	n, _ := c.Read(buf)
	if !strings.HasPrefix(string(buf[:n]), "HTTP/1.1 5") {
		t.Fatalf("want a 5xx for an exit that is not there, got %q", buf[:n])
	}
}

// Only the phone's own apps: a device on the network is turned away.
func TestPortProxyRefusesTheNetwork(t *testing.T) {
	p := NewPortProxy(NewExit("192.0.2.1", "x.example", "u", "p"))
	if p.allow(net.ParseIP("192.168.1.20")) || !p.allow(net.ParseIP("127.0.0.1")) {
		t.Fatal("a port proxy should let in the loopback and nothing else")
	}
}
