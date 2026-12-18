package core

// The user's own server's API: where server + exit is told which provider
// exit to leave by. The desktop's tunnel.set_exit, for the phone.
//
// One PUT, and the change takes effect on the next connection through /ex,
// with nothing restarted at either end. The account goes with it - the
// chosen exit's own provider's - so the server never needs one of its own
// and the install line never carries one.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// SetExit points the server's multi-IP mode at exitIP, with that exit's
// provider credential. host is the server's IP or domain and port its TLS
// port (0 for 443); pin is its
// certificate's SHA-256 when it is reached by IP. tlsName is the name the
// exit's certificate serves (Server.Name): see exitChainTLS.
func SetExit(host string, port int, apiPassword, pin, exitIP, user, password, name, tlsName string, timeout time.Duration) error {
	return setChain(host, port, apiPassword, pin, "exit-chain", exitIP, user, password, name, tlsName, timeout)
}

// SetSlot points one exported location - loc-<k> on the server, which the
// links handed to other devices are routed to - at exitIP. The same node as
// SetExit writes, under another chain's name.
func SetSlot(host string, port int, apiPassword, pin string, k int, exitIP, user, password, name, tlsName string, timeout time.Duration) error {
	if k < 1 {
		return fmt.Errorf("slot %d is not one the server has: they start at 1", k)
	}
	return setChain(host, port, apiPassword, pin, fmt.Sprintf("loc-%d", k), exitIP, user, password, name, tlsName, timeout)
}

func setChain(host string, port int, apiPassword, pin, chain, exitIP, user, password, name, tlsName string, timeout time.Duration) error {
	if name == "" {
		name = "current"
	}
	// An address alone is the proxy on 443; "ip:port" for a provider whose
	// proxy is elsewhere - NordVPN's on 89 (ProxyPortFor).
	addr := net.JoinHostPort(exitIP, "443")
	if _, _, err := net.SplitHostPort(exitIP); err == nil {
		addr = exitIP
	}
	body := chainBody(chain, addr, user, password, name, tlsName)
	_, err := ServerAPI(host, port, apiPassword, pin, http.MethodPut, "config/chains/"+chain, body, timeout)
	return err
}

// sniFromServer are the exits the server dials by name.
//
// The opposite of what exit.go does from the phone, and only for these. From
// the phone a handshake naming *.prod.surfshark.com or *.proxy.nordvpn.com is
// killed on the line (2026-12-18: Nord de1154 with no SNI 2.9 MB/s down,
// with its name cut in 90 ms). From the server in Iran it is the other way
// round for Windscribe: measured 2026-12-18 on de-045 and de-047, no SNI
// carried 6-7 KB/s down and no upload at all, while the real .totallyacdn.com
// name carried ~930 KB/s down and ~330 KB/s up. Checking the certificate cost
// nothing there, and without it the server hands the account's password to
// whoever answers at that address. Nord fails from that server either way;
// Surfshark keeps the no-name dial.
var sniFromServer = []string{".totallyacdn.com"}

// exitChainTLS is the tls block of an exit-chain node whose certificate
// serves tlsName.
func exitChainTLS(tlsName string) map[string]any {
	n := strings.TrimSuffix(strings.ToLower(strings.TrimSpace(tlsName)), ".")
	for _, suffix := range sniFromServer {
		if strings.HasSuffix(n, suffix) {
			return map[string]any{"secure": true, "serverName": n}
		}
	}
	return map[string]any{"secure": false}
}

// ChainJSON is one chain as the server has it now, for putting back later -
// what an export does with the server's own exit-chain, which finding each
// location's best exit moves about.
func ChainJSON(host string, port int, apiPassword, pin, chain string, timeout time.Duration) (string, error) {
	out, err := ServerAPI(host, port, apiPassword, pin, http.MethodGet, "config/chains/"+chain, nil, timeout)
	if err != nil {
		return "", err
	}
	// gost wraps the object: {"data": {...}}.
	var wrapped struct {
		Data json.RawMessage `json:"data"`
	}
	if json.Unmarshal(out, &wrapped) != nil || len(wrapped.Data) == 0 || string(wrapped.Data) == "null" {
		return "", fmt.Errorf("the server has no chain called %s", chain)
	}
	return string(wrapped.Data), nil
}

// PutChainJSON puts back a chain ChainJSON read.
func PutChainJSON(host string, port int, apiPassword, pin, chain, body string, timeout time.Duration) error {
	_, err := ServerAPI(host, port, apiPassword, pin, http.MethodPut, "config/chains/"+chain, []byte(body), timeout)
	return err
}

// PersistServer writes the server's running configuration to the file it
// starts from, so what was set through the API outlives a restart. Without
// it, exported locations would all go back to the installer's placeholder -
// one that refuses - the next time the server rebooted.
func PersistServer(host string, port int, apiPassword, pin string, timeout time.Duration) error {
	_, err := ServerAPI(host, port, apiPassword, pin, http.MethodPost,
		"config?format=yaml&path=/etc/gost/config.yaml", nil, timeout)
	return err
}

// apiHost is the host part of the API's URL: the server's own TLS port when
// the installer was given one other than 443, nothing extra otherwise.
func apiHost(host string, port int) string {
	if tlsPort(port) == 443 {
		return host
	}
	return net.JoinHostPort(host, strconv.Itoa(tlsPort(port)))
}

// apiTries and apiPause are how hard ServerAPI tries: a connection cut
// short, or a 5xx while the server is busy, is tried again after 1s and
// then 2s. A refusal, a timeout or a 4xx is not - those are the answer.
var (
	apiTries = 3
	apiPause = time.Second
)

// passing are the answers that mean "not now" rather than "no".
func passing(code int) bool {
	return code == 500 || code == 502 || code == 503 || code == 504
}

// cutShort is a connection that was opened and then cut: worth one more
// try, unlike one that was refused or never answered. What the desktop
// first met as an SSL EOF on its first call of the day.
func cutShort(err error) bool {
	return errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) ||
		errors.Is(err, syscall.ECONNRESET) || errors.Is(err, syscall.ECONNABORTED) ||
		said(err, "connection reset", "forcibly closed")
}

// said is a match on the error's words as well as its value: on Windows,
// where these tests run, the socket errors are WSA numbers that are not the
// syscall constants Android returns.
func said(err error, words ...string) bool {
	msg := err.Error()
	for _, w := range words {
		if strings.Contains(msg, w) {
			return true
		}
	}
	return false
}

// apiSaid is a failed request to the server as the end of a sentence, in
// the desktop's words, so the two apps say the same thing.
func apiSaid(err error) string {
	var ne net.Error
	switch {
	case errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF):
		return "the connection to your server was cut before it answered"
	case errors.Is(err, syscall.ECONNRESET) || said(err, "connection reset", "forcibly closed"):
		return "the connection to your server was reset"
	case errors.Is(err, syscall.ECONNABORTED):
		return "something on this phone cut the connection to your server"
	case errors.Is(err, syscall.ECONNREFUSED) || said(err, "connection refused", "actively refused"):
		return "your server refused the connection"
	case errors.Is(err, ErrPinChanged):
		return err.Error()
	case errors.As(err, &ne) && ne.Timeout():
		return "your server did not answer in time"
	}
	said := err.Error()
	if len(said) > 160 {
		said = said[:160]
	}
	return said
}

// serverSays is gost's own word on an error, from its JSON body: " (msg)"
// or nothing.
func serverSays(body []byte) string {
	var answer struct {
		Msg string `json:"msg"`
	}
	if json.Unmarshal(body, &answer) != nil || answer.Msg == "" {
		return ""
	}
	if len(answer.Msg) > 120 {
		answer.Msg = answer.Msg[:120]
	}
	return " (" + answer.Msg + ")"
}

// ServerAPI is one request to the server's API, straight to it - protected
// out of the phone's own tunnel, and pinned when the server is an address.
// Tried up to three times when the connection is cut or the server answers
// 5xx; see apiTries.
func ServerAPI(host string, port int, apiPassword, pin, method, path string, body []byte, timeout time.Duration) ([]byte, error) {
	tr := &http.Transport{DialContext: (&net.Dialer{Timeout: timeout, Control: dialControl}).DialContext}
	if net.ParseIP(host) != nil {
		tr.TLSClientConfig = PinnedTLS(pin, nil)
	}
	defer tr.CloseIdleConnections()
	client := &http.Client{Timeout: timeout, Transport: tr}
	url := "https://" + apiHost(host, port) + "/api/" + path
	shown := strings.SplitN(path, "?", 2)[0]

	var last error
	for attempt := 0; attempt < apiTries; attempt++ {
		if attempt > 0 {
			time.Sleep(apiPause * time.Duration(attempt))
		}
		out, again, err := apiOnce(client, url, method, path, shown, apiPassword, body, timeout)
		if err == nil {
			return out, nil
		}
		last = err
		if !again {
			break
		}
	}
	return nil, last
}

// apiOnce is one try, and whether another is worth making.
func apiOnce(client *http.Client, url, method, path, shown, apiPassword string, body []byte, timeout time.Duration) ([]byte, bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	var reader io.Reader
	if body != nil {
		reader = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, url, reader)
	if err != nil {
		return nil, false, err
	}
	req.SetBasicAuth("relay", apiPassword)
	req.Header.Set("User-Agent", "Relay (ovpn-pin phone)")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, cutShort(err), errors.New(apiSaid(err))
	}
	defer resp.Body.Close()
	out, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	switch {
	case resp.StatusCode == http.StatusUnauthorized:
		return nil, false, fmt.Errorf("the server refused the API password")
	case resp.StatusCode == http.StatusNotFound && strings.HasPrefix(path, "config/chains/loc-"):
		return nil, false, fmt.Errorf("the server has no exported locations - run the installer from this version again")
	case resp.StatusCode/100 != 2:
		return nil, passing(resp.StatusCode), fmt.Errorf("the server answered %d to %s %s%s",
			resp.StatusCode, method, shown, serverSays(out))
	}
	return out, false, nil
}
