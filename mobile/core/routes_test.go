package core

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fakeWay carries every Open to one local listener, and counts them.
type fakeWay struct {
	to     string
	opened atomic.Int32
	fail   error
}

func (f *fakeWay) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	f.opened.Add(1)
	if f.fail != nil {
		return nil, nil, f.fail
	}
	c, err := net.DialTimeout("tcp", f.to, timeout)
	return c, nil, err
}

// silent is this line's resolver: it takes the connection and says nothing.
func silent(t *testing.T) string {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			t.Cleanup(func() { c.Close() })
		}
	}()
	return l.Addr().String()
}

func withResolvers(t *testing.T, endpoints ...string) {
	was := Resolvers["cloudflare"]
	Resolvers["cloudflare"] = endpoints
	t.Cleanup(func() { Resolvers["cloudflare"] = was })
}

func withLive(t *testing.T, w Way) {
	SetLive(w)
	t.Cleanup(func() { SetLive(nil) })
}

// The bug the phone had: connected, and a sign-in still waited out the whole
// deadline on a resolver nobody needed, then failed as if nothing were up.
func TestFetchGoesThroughTheTunnelBeforeAnyLookup(t *testing.T) {
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Write([]byte(`{"data":{"token":"t"}}`))
	}))
	defer api.Close()

	hang := silent(t)
	withResolvers(t, "http://"+hang+"/dns-query")
	way := &fakeWay{to: strings.TrimPrefix(api.URL, "http://")}
	withLive(t, way)

	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	start := time.Now()
	status, body, err := Fetch(ctx, "api.example", "http://api.example/AuthToken/login",
		"GET", nil, nil, 4*time.Second)
	if err != nil {
		t.Fatalf("connected, and still: %v", err)
	}
	if status != 200 || !strings.Contains(string(body), "token") {
		t.Fatalf("got %d %q", status, body)
	}
	if took := time.Since(start); took > time.Second {
		t.Fatalf("took %s - something was waited on before the tunnel", took)
	}
	if way.opened.Load() != 1 {
		t.Fatalf("the tunnel was opened %d times, want 1", way.opened.Load())
	}
}

// When the tunnel itself is what failed, that is the failure to show - not
// the direct line's, which fails on this line every time.
func TestFetchSaysWhatTheTunnelSaid(t *testing.T) {
	withResolvers(t) // nothing to look up with: no pinned routes
	withLive(t, &fakeWay{fail: errors.New("no proxy for this account")})

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	_, _, err := Fetch(ctx, "api.invalid", "http://api.invalid/x", "GET", nil, nil, 3*time.Second)
	if err == nil {
		t.Fatal("nothing should have answered")
	}
	if !strings.Contains(err.Error(), "through the connection that is up") ||
		!strings.Contains(err.Error(), "no proxy for this account") {
		t.Fatalf("said %q", err)
	}
}

// Not connected: nothing changes - direct, and the lookup only after it.
func TestFetchWithNothingUpStaysDirect(t *testing.T) {
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Write([]byte(`[]`))
	}))
	defer api.Close()
	hang := silent(t)
	withResolvers(t, "http://"+hang+"/dns-query")
	SetLive(nil)

	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	start := time.Now()
	if _, _, err := Fetch(ctx, "127.0.0.1", api.URL, "GET", nil, nil, 4*time.Second); err != nil {
		t.Fatal(err)
	}
	if took := time.Since(start); took > time.Second {
		t.Fatalf("took %s - the lookup ran before the direct line was tried", took)
	}
}
