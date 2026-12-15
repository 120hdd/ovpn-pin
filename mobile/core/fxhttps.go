package core

import (
	"context"
	"errors"
	"net"
	"sync"
	"time"
)

// Firefox Accounts and the phone's own HTTPS.
//
// api.accounts.firefox.com sits behind Fastly, which answers Go's TLS client
// with an empty 406 - a challenge only a browser can take - on every call
// that matters (the token for a session, the token for a refresh). The same
// requests from Python, curl or a browser get Mozilla's own answer. So on the
// phone those calls are made by the platform's HTTPS client, which the app
// hands in here; what this side keeps is the route. With a way out carrying,
// the platform client is given a loopback proxy onto that way, so the call
// goes where the core's own fetch would have sent it.

// FxHTTPS makes one HTTPS request with the platform's client. proxy is
// "127.0.0.1:port" to go through, or "" to go on the line.
type FxHTTPS func(ctx context.Context, method, url string, headers map[string]string,
	body []byte, proxy string, timeout time.Duration) (int, []byte, error)

var (
	fxHTTPSMu sync.RWMutex
	fxHTTPS   FxHTTPS
)

// SetFirefoxHTTPS hands in the platform's client; nil goes back to the
// core's own fetch.
func SetFirefoxHTTPS(f FxHTTPS) {
	fxHTTPSMu.Lock()
	fxHTTPS = f
	fxHTTPSMu.Unlock()
}

// fxFetch is one call to host, by the platform's client when there is one.
func fxFetch(ctx context.Context, host, url, method string, headers map[string]string,
	body []byte, timeout time.Duration) (int, []byte, error) {

	fxHTTPSMu.RLock()
	do := fxHTTPS
	fxHTTPSMu.RUnlock()
	if do == nil {
		return Fetch(ctx, host, url, method, headers, body, timeout)
	}

	proxy := ""
	if w := LiveWay(); w != nil {
		ln, err := net.Listen("tcp4", "127.0.0.1:0")
		if err != nil {
			return 0, nil, err
		}
		p := NewLANProxy(wayBackend{w}, "")
		p.LoopbackOnly()
		if err := p.Serve(ln); err != nil {
			return 0, nil, err
		}
		defer p.Close()
		proxy = ln.Addr().String()
	}

	status, got, err := do(ctx, method, url, headers, body, proxy, timeout)
	if err != nil {
		if proxy != "" {
			return 0, nil, errors.New("through the connection that is up: " + err.Error())
		}
		return 0, nil, err
	}
	if !looksJSON(got) {
		return 0, nil, errors.New("a block page came back rather than " + host)
	}
	return status, got, nil
}

// wayBackend is a way out as a loopback proxy's backend: everything through
// it, nothing around it.
type wayBackend struct{ w Way }

func (b wayBackend) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	return b.w.Open(target, timeout)
}

func (wayBackend) Straight(string) bool { return false }

func (wayBackend) DialStraight(context.Context, string, time.Duration) (net.Conn, error) {
	return nil, errors.New("nothing goes around the way out here")
}

func (wayBackend) Hosts() *Hosts { return nil }
