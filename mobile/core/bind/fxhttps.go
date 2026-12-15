package relay

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// FirefoxHTTPS is the phone's own HTTPS client, for the calls to Firefox
// Accounts that Fastly will not take from Go's (see core/fxhttps.go).
//
// Request makes one request. headers is a JSON object of names to values, body
// the request body ("" for none), proxy "127.0.0.1:port" to go through or ""
// for the line. The answer is JSON: {"status": int, "body": text} or
// {"error": text}.
type FirefoxHTTPS interface {
	Request(method, url, headers, body, proxy string, timeoutMs int) string
}

// SetFirefoxHTTPS hands the platform's client to the core; nil takes it back.
func SetFirefoxHTTPS(h FirefoxHTTPS) {
	if h == nil {
		core.SetFirefoxHTTPS(nil)
		return
	}
	core.SetFirefoxHTTPS(func(ctx context.Context, method, url string, headers map[string]string,
		body []byte, proxy string, timeout time.Duration) (int, []byte, error) {

		head, _ := json.Marshal(headers)
		type answer struct {
			Status int    `json:"status"`
			Body   string `json:"body"`
			Error  string `json:"error"`
		}
		done := make(chan answer, 1)
		go func() {
			var a answer
			if err := json.Unmarshal([]byte(h.Request(method, url, string(head), string(body), proxy,
				int(timeout/time.Millisecond))), &a); err != nil {
				a.Error = "the phone's HTTPS answered something unreadable"
			}
			done <- a
		}()
		select {
		case a := <-done:
			if a.Error != "" {
				return 0, nil, errors.New(a.Error)
			}
			return a.Status, []byte(a.Body), nil
		case <-ctx.Done():
			return 0, nil, ctx.Err()
		}
	})
}
