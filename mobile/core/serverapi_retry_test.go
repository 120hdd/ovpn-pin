package core

import (
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// apiServer answers with the given steps in turn: an HTTP status, or 0 to
// cut the connection without a word - what the desktop met as an SSL EOF on
// its first call of the day, and the phone can meet the same way.
func apiServer(t *testing.T, body string, steps ...int) (string, int, *int32) {
	t.Helper()
	var calls int32
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt32(&calls, 1)
		code := steps[len(steps)-1]
		if int(n) <= len(steps) {
			code = steps[n-1]
		}
		if code == 0 {
			conn, _, _ := w.(http.Hijacker).Hijack()
			conn.Close()
			return
		}
		w.WriteHeader(code)
		if code != 200 {
			w.Write([]byte(body))
		} else {
			w.Write([]byte(`{"data":{}}`))
		}
	}))
	t.Cleanup(srv.Close)
	host, port, _ := net.SplitHostPort(strings.TrimPrefix(srv.URL, "https://"))
	p, _ := strconv.Atoi(port)
	old := apiPause
	apiPause = 0
	t.Cleanup(func() { apiPause = old })
	return host, p, &calls
}

func TestServerAPIRetriesA500(t *testing.T) {
	host, port, calls := apiServer(t, `{"msg":"busy"}`, 500, 503, 200)
	if _, err := ServerAPI(host, port, "pw", "", "PUT", "config/chains/exit-chain", []byte("{}"), 5*time.Second); err != nil {
		t.Fatalf("a busy server was not tried again: %v", err)
	}
	if *calls != 3 {
		t.Fatalf("%d calls, want 3", *calls)
	}
}

func TestServerAPIRetriesACutConnection(t *testing.T) {
	host, port, calls := apiServer(t, "", 0, 200)
	if _, err := ServerAPI(host, port, "pw", "", "PUT", "config/chains/exit-chain", []byte("{}"), 5*time.Second); err != nil {
		t.Fatalf("a cut connection was not tried again: %v", err)
	}
	if *calls != 2 {
		t.Fatalf("%d calls, want 2", *calls)
	}
}

func TestServerAPIGivesUpAfterThree(t *testing.T) {
	host, port, calls := apiServer(t, `{"msg":"chain exit-chain not found"}`, 500)
	_, err := ServerAPI(host, port, "pw", "", "PUT", "config/chains/exit-chain", []byte("{}"), 5*time.Second)
	if err == nil || *calls != 3 {
		t.Fatalf("calls %d, err %v", *calls, err)
	}
	if want := "the server answered 500 to PUT config/chains/exit-chain (chain exit-chain not found)"; err.Error() != want {
		t.Fatalf("said %q, want %q", err, want)
	}
}

func TestServerAPIDoesNotRetryAnAnswer(t *testing.T) {
	for _, c := range []struct {
		code int
		said string
	}{
		{401, "the server refused the API password"},
		{400, "the server answered 400 to PUT config/chains/exit-chain (bad hop)"},
	} {
		host, port, calls := apiServer(t, `{"msg":"bad hop"}`, c.code, 200)
		_, err := ServerAPI(host, port, "pw", "", "PUT", "config/chains/exit-chain", []byte("{}"), 5*time.Second)
		if err == nil || err.Error() != c.said || *calls != 1 {
			t.Fatalf("%d: calls %d, err %v", c.code, *calls, err)
		}
	}
}

func TestServerAPISaysWhatHappened(t *testing.T) {
	// Nothing listens here: refused, said in words, and not tried again.
	ln, _ := net.Listen("tcp4", "127.0.0.1:0")
	port := ln.Addr().(*net.TCPAddr).Port
	ln.Close()
	start := time.Now()
	_, err := ServerAPI("127.0.0.1", port, "pw", "", "GET", "config", nil, 3*time.Second)
	if err == nil || !strings.Contains(err.Error(), "refused the connection") {
		t.Fatalf("said %v", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("a refusal was tried again")
	}
}
