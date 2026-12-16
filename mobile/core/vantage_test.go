package core

import (
	"crypto/tls"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"net/http/httptest"
)

// A way that dials the target itself: the server, played by this test.
type straightWay struct{ dialed []string }

func (w *straightWay) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	w.dialed = append(w.dialed, target)
	c, err := net.DialTimeout("tcp", target, timeout)
	return c, nil, err
}

// A way to a server that cannot reach anything: the tunnel opens and closes.
type deadEndWay struct{}

func (deadEndWay) Open(string, time.Duration) (net.Conn, []byte, error) {
	a, b := net.Pipe()
	b.Close()
	return a, nil, nil
}

func TestVantageHasAStoreOfItsOwn(t *testing.T) {
	dir := t.TempDir()
	SetDataDir(dir)
	t.Cleanup(func() { SetVantage("", nil) })
	os.MkdirAll(StateDir(), 0o755)

	yes := true
	SaveReach(map[string]ReachRec{"here.ovpn": {OK: &yes}})
	SetVantage("relay-46.29.34.53", &straightWay{})
	if got := filepath.Base(ReachPath()); got != "reach-relay-46.29.34.53.json" {
		t.Fatalf("relay store is %s", got)
	}
	if len(LoadReach()) != 0 {
		t.Fatal("the relay's store read this line's records")
	}
	SaveReach(map[string]ReachRec{"there.ovpn": {OK: &yes}})
	if _, ok := LoadReachHere()["here.ovpn"]; !ok {
		t.Fatal("this line's records were overwritten by the relay's")
	}
	SetVantage("", &straightWay{})
	if reachVia() != nil || filepath.Base(ReachPath()) != "reach.json" {
		t.Fatal("back to this line still dials through the server")
	}
	if _, ok := LoadReach()["there.ovpn"]; ok {
		t.Fatal("this line reads the relay's records")
	}
}

// Through the server the ping is the exit's TLS answer, dialled by the
// server; an exit the server cannot reach is said to be the server's.
func TestThePingGoesThroughTheServer(t *testing.T) {
	ts := httptest.NewUnstartedServer(nil)
	ts.TLS = &tls.Config{}
	ts.StartTLS()
	defer ts.Close()
	host, port, _ := net.SplitHostPort(ts.Listener.Addr().String())

	w := &straightWay{}
	conn, _, err := w.Open(net.JoinHostPort(host, port), time.Second)
	if err != nil {
		t.Fatal(err)
	}
	conn.Close()

	// helloThrough asks for :443; the test's server is elsewhere, so the way
	// is pointed at it whatever port is asked.
	redirect := wayFunc(func(_ string, timeout time.Duration) (net.Conn, []byte, error) {
		return w.Open(net.JoinHostPort(host, port), timeout)
	})
	t.Cleanup(func() { SetVantage("", nil) })
	SetVantage("relay-x", redirect)
	if err := ping1(host, 2*time.Second); err != nil {
		t.Fatalf("a TLS exit through the server did not answer the ping: %v", err)
	}

	SetVantage("relay-x", deadEndWay{})
	err = ping1("192.0.2.1", time.Second)
	if err == nil || !strings.Contains(err.Error(), "your server") {
		t.Fatalf("an exit the server cannot reach said %v", err)
	}
}

type wayFunc func(string, time.Duration) (net.Conn, []byte, error)

func (f wayFunc) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	return f(target, timeout)
}
