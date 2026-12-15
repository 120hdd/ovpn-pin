package core

// Firefox VPN, on a phone. A port of app/firefox.py, so where the two
// disagree the Python is the one that was measured against a real account.
//
// What it is: not WireGuard. Each exit is an HTTPS CONNECT proxy behind
// Fastly (`*.m1.fastly-masque.net:2499`) that takes a short-lived signed pass
// as `Proxy-Authorization: Bearer`. So it is one more fleet of the exits this
// app already races, tests and carries - Exit does the Bearer, the SNI and
// the one extra root; this file is the account side.
//
// How a person gets one:
//
//  1. Firefox account sign-in, on Mozilla's own page in a window. Email,
//     password, captcha and codes go into that page and never through here.
//     What comes out of it is the session token the page keeps for itself
//     (FirefoxSessionFrom reads it out of the page's storage).
//  2. The session token buys an OAuth refresh token for the VPN scope
//     (HAWK-signed), and is then spent. Only the refresh token is kept.
//  3. The refresh token buys an access token, the access token a pass from
//     Mozilla's guardian. The pass lasts ten minutes. A 403 there means the
//     account was never switched on for the VPN: one activate, ask again.
//
// There is no password box and there will not be one: Mozilla's front door
// answers a login that does not come from a browser with an empty 406, and
// getting past that from code is not something this app does.

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	_ "embed"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"crypto/x509"
	"time"
)

const (
	fxAPI      = "https://api.accounts.firefox.com"
	fxAPIHost  = "api.accounts.firefox.com"
	fxGuardian = "https://vpn.mozilla.org"
	fxGuardHost = "vpn.mozilla.org"
	fxListHost = "firefox.settings.services.mozilla.com"
	fxList     = "https://" + fxListHost + "/v1/buckets/main/collections/vpn-serverlist/records"

	// Firefox's own OAuth client and the scope its VPN asks for.
	fxClientID = "5882386c6d801776"
	fxScope    = "profile https://identity.mozilla.com/apps/vpn"

	// A client's name, not a browser's: this is not a browser. (What Fastly
	// turns away is Go's TLS client itself, whatever the name - see
	// fxhttps.go for how the account calls avoid it on the phone.)
	fxUA = "relay-android"

	// FirefoxProxyPort is where Mozilla's proxies answer.
	FirefoxProxyPort = 2499
	// FirefoxBearer is what an Exit takes as its "user" to mean the password
	// is a bearer pass.
	FirefoxBearer = "bearer"

	fastlySuffix = ".fastly-masque.net"
	// fxMark tells a Firefox config from the others the way `.ws.` and `.nv.`
	// do: "de-muc.fx.muc139.m1.fastly-masque.net_23.235.42.8.ovpn".
	fxMark = ".fx."

	// A pass is renewed this long before it runs out, so that nothing
	// opening a connection in the last stretch is handed one about to be
	// refused. An access token the same, which lasts a day.
	FirefoxPassMargin   = 150 * time.Second
	FirefoxAccessMargin = 120 * time.Second
)

// The Sectigo E46 root Mozilla's proxies chain to. Absent from older phones'
// stores, and Go does not fetch what the store lacks, so the handshake fails
// with "unknown authority" on a certificate that is perfectly good. It is a
// public root; it is trusted for *.fastly-masque.net exits only - nothing
// else is checked against it.
//
//go:embed fastlyroot.pem
var fastlyRootPEM []byte

var (
	fastlyOnce sync.Once
	fastlyPool *x509.CertPool
)

// fastlyRoots is the platform's store plus that one root.
func fastlyRoots() *x509.CertPool {
	fastlyOnce.Do(func() {
		pool := exitRoots().Clone()
		pool.AppendCertsFromPEM(fastlyRootPEM)
		fastlyPool = pool
	})
	return fastlyPool
}

// firefoxPass is the pass in use now. The app renews it and says so here;
// every bearer Exit reads it afresh for each CONNECT.
var firefoxPass atomic.Pointer[string]

// SetFirefoxPass hands the core the current pass.
func SetFirefoxPass(pass string) {
	if pass == "" {
		firefoxPass.Store(nil)
		return
	}
	firefoxPass.Store(&pass)
}

// -- HAWK: how Firefox Accounts wants a session token used ------------------

func hkdf(key, info []byte, size int) []byte {
	mac := hmac.New(sha256.New, make([]byte, 32))
	mac.Write(key)
	prk := mac.Sum(nil)
	var out, block []byte
	for i := byte(1); len(out) < size; i++ {
		m := hmac.New(sha256.New, prk)
		m.Write(block)
		m.Write(info)
		m.Write([]byte{i})
		block = m.Sum(nil)
		out = append(out, block...)
	}
	return out[:size]
}

// FirefoxHawk is the Authorization header for one request signed with a
// session token. The token is never sent: it is stretched into an id and a
// key, and the key signs the method, path and a hash of the body.
func FirefoxHawk(sessionHex, method, path, payload string, now time.Time, nonce string) (string, error) {
	raw, err := hex.DecodeString(sessionHex)
	if err != nil {
		return "", fmt.Errorf("that is not a session token: %w", err)
	}
	material := hkdf(raw, []byte("identity.mozilla.com/picl/v1/sessionToken"), 96)
	id, key := hex.EncodeToString(material[:32]), material[32:64]
	ts := fmt.Sprintf("%d", now.Unix())
	if nonce == "" {
		b := make([]byte, 4)
		_, _ = rand.Read(b)
		nonce = hex.EncodeToString(b)
	}
	sum := sha256.Sum256([]byte("hawk.1.payload\napplication/json\n" + payload + "\n"))
	body := base64.StdEncoding.EncodeToString(sum[:])
	base := "hawk.1.header\n" + ts + "\n" + nonce + "\n" + method + "\n" + path + "\n" +
		fxAPIHost + "\n443\n" + body + "\n\n"
	m := hmac.New(sha256.New, key)
	m.Write([]byte(base))
	mac := base64.StdEncoding.EncodeToString(m.Sum(nil))
	return fmt.Sprintf(`Hawk id="%s", ts="%s", nonce="%s", hash="%s", mac="%s"`,
		id, ts, nonce, body, mac), nil
}

// -- talking to Mozilla ------------------------------------------------------

// FxError is something between here and Mozilla saying no. Errno is Firefox
// Accounts' own number when it gave one.
type FxError struct {
	Message string
	Status  int
	Errno   int
}

func (e *FxError) Error() string { return e.Message }

// asApi is the same refusal in the shape the bound layer already reports.
func (e *FxError) asApi() *ApiError { return &ApiError{Message: e.Message, Code: e.Status} }

func fxHeaders(extra map[string]string) map[string]string {
	h := map[string]string{"User-Agent": fxUA, "Accept": "application/json"}
	for k, v := range extra {
		h[k] = v
	}
	return h
}

// fxa is one call to Firefox Accounts, signed when a session is given.
func fxa(ctx context.Context, method, path string, body any, session string,
	timeout time.Duration) (map[string]any, error) {

	var payload []byte
	headers := fxHeaders(nil)
	text := ""
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		payload, text = b, string(b)
		headers["Content-Type"] = "application/json"
	}
	if session != "" {
		h, err := FirefoxHawk(session, method, "/v1"+path, text, time.Now(), "")
		if err != nil {
			return nil, err
		}
		headers["Authorization"] = h
	}
	status, answer, err := fxFetch(ctx, fxAPIHost, fxAPI+"/v1"+path, method, headers, payload, timeout)
	if err != nil {
		return nil, &FxError{Message: "Could not reach Mozilla - " + err.Error()}
	}
	got := map[string]any{}
	_ = json.Unmarshal(answer, &got)
	if status >= 400 {
		msg, _ := got["message"].(string)
		if msg == "" {
			msg, _ = got["error"].(string)
		}
		if msg == "" {
			msg = fmt.Sprintf("Mozilla answered %d for %s", status, path)
		}
		errno, _ := got["errno"].(float64)
		return nil, &FxError{Message: msg, Status: status, Errno: int(errno)}
	}
	return got, nil
}

// FxTokens is what an account is kept as: a refresh token that never goes
// away, and the access token it last bought.
type FxTokens struct {
	Access    string `json:"access"`
	Refresh   string `json:"refresh"`
	AccessExp int64  `json:"accessExp"` // unix seconds
}

func fxTokensFrom(got map[string]any, keepRefresh string) (FxTokens, error) {
	access, _ := got["access_token"].(string)
	refresh, _ := got["refresh_token"].(string)
	if refresh == "" {
		refresh = keepRefresh
	}
	if access == "" || refresh == "" {
		return FxTokens{}, &FxError{Message: "Mozilla issued no token for the VPN."}
	}
	life, _ := got["expires_in"].(float64)
	if life <= 0 {
		life = 3600
	}
	return FxTokens{Access: access, Refresh: refresh,
		AccessExp: time.Now().Unix() + int64(life)}, nil
}

// FirefoxOAuthFromSession is step 2: the refresh token for the VPN scope.
// Retried briefly while Firefox Accounts still says the session is not
// confirmed (errno 104, 138) - the page keeps asking for a code after it has
// handed the token over.
func FirefoxOAuthFromSession(ctx context.Context, session string, timeout time.Duration) (FxTokens, error) {
	body := map[string]any{"client_id": fxClientID, "grant_type": "fxa-credentials",
		"access_type": "offline", "scope": fxScope}
	var last error
	for attempt := 0; attempt < 5; attempt++ {
		got, err := fxa(ctx, "POST", "/oauth/token", body, session, timeout)
		if err == nil {
			return fxTokensFrom(got, "")
		}
		last = err
		var fe *FxError
		if asFx(err, &fe) && (fe.Errno == 104 || fe.Errno == 138) && attempt < 4 {
			select {
			case <-time.After(3 * time.Second):
				continue
			case <-ctx.Done():
				return FxTokens{}, ctx.Err()
			}
		}
		break
	}
	return FxTokens{}, last
}

func asFx(err error, target **FxError) bool {
	fe, ok := err.(*FxError)
	if ok {
		*target = fe
	}
	return ok
}

// FirefoxRefreshAccess buys a new access token with the refresh token.
func FirefoxRefreshAccess(ctx context.Context, refresh string, timeout time.Duration) (FxTokens, error) {
	got, err := fxa(ctx, "POST", "/oauth/token", map[string]any{
		"client_id": fxClientID, "grant_type": "refresh_token",
		"refresh_token": refresh, "scope": fxScope}, "", timeout)
	if err != nil {
		return FxTokens{}, err
	}
	return fxTokensFrom(got, refresh)
}

// FirefoxDestroySession spends the session token. A session left alive is
// listed on the Mozilla account as a device called "unknown", and nothing
// here needs it again.
func FirefoxDestroySession(ctx context.Context, session string, timeout time.Duration) bool {
	_, err := fxa(ctx, "POST", "/session/destroy", map[string]any{}, session, timeout)
	return err == nil
}

// FirefoxComplete is what the sign-in window handed back, made into a refresh
// token, and the session spent.
func FirefoxComplete(ctx context.Context, session string, timeout time.Duration) (FxTokens, error) {
	t, err := FirefoxOAuthFromSession(ctx, session, timeout)
	if err != nil {
		return FxTokens{}, err
	}
	FirefoxDestroySession(ctx, session, timeout)
	return t, nil
}

var sessionRe = regexp.MustCompile(`"sessionToken"\s*:\s*"([0-9a-f]{64})"`)
var hex64 = regexp.MustCompile(`^[0-9a-f]{64}$`)

// FxSession is what the sign-in page leaves in its own storage.
type FxSession struct {
	Session  string `json:"session"`
	Email    string `json:"email"`
	UID      string `json:"uid"`
	Verified bool   `json:"verified"`
}

// FirefoxSessionFrom reads the account out of what the page keeps in
// localStorage under `__fxa_storage.accounts`, or reports none.
func FirefoxSessionFrom(value string) (FxSession, bool) {
	var parsed map[string]map[string]any
	if json.Unmarshal([]byte(value), &parsed) == nil {
		keys := make([]string, 0, len(parsed))
		for k := range parsed {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, uid := range keys {
			entry := parsed[uid]
			tok, _ := entry["sessionToken"].(string)
			if !hex64.MatchString(tok) {
				continue
			}
			email, _ := entry["email"].(string)
			id, _ := entry["uid"].(string)
			if id == "" {
				id = uid
			}
			verified := true
			if v, ok := entry["verified"].(bool); ok {
				verified = v
			}
			return FxSession{Session: tok, Email: email, UID: id, Verified: verified}, true
		}
	}
	if m := sessionRe.FindStringSubmatch(value); m != nil {
		return FxSession{Session: m[1], Verified: true}, true
	}
	return FxSession{}, false
}

// -- the pass ----------------------------------------------------------------

// FxPass is one pass: its text, when it stops working, and the quota Mozilla
// reported (zero when it did not).
type FxPass struct {
	Token string `json:"pass"`
	Exp   int64  `json:"exp"` // unix seconds, on this phone's clock
}

func fxClaims(token string) map[string]any {
	parts := strings.Split(token, ".")
	if len(parts) < 2 {
		return nil
	}
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(parts[1], "="))
	if err != nil {
		return nil
	}
	out := map[string]any{}
	if json.Unmarshal(raw, &out) != nil {
		return nil
	}
	return out
}

// FirefoxExpiresAt is when a pass stops working, on this phone's clock.
//
// The claims are Mozilla's clock. When this one disagrees by more than a
// minute the pass is taken to be good for its stated length from the moment
// it arrived, as Firefox does - otherwise a clock that is slow here would
// keep a dead pass for hours.
func FirefoxExpiresAt(claims map[string]any, received time.Time) int64 {
	now := float64(received.Unix())
	exp, _ := claims["exp"].(float64)
	start, _ := claims["nbf"].(float64)
	if start == 0 {
		start, _ = claims["iat"].(float64)
	}
	if exp == 0 || exp <= start {
		return 0
	}
	if d := start - now; d > 60 || d < -60 {
		return int64(now + (exp - start))
	}
	return int64(exp)
}

// FirefoxFetchPass is step 3. A 403 switches the account on once.
func FirefoxFetchPass(ctx context.Context, access string, timeout time.Duration) (FxPass, error) {
	ask := func(method, path string) (int, []byte, error) {
		return Fetch(ctx, fxGuardHost, fxGuardian+path, method, fxHeaders(map[string]string{
			"Authorization": "Bearer " + access, "Content-Type": "application/json",
			"Cache-Control": "max-age=0"}), nil, timeout)
	}
	status, raw, err := ask("GET", "/api/v1/fpn/token")
	if err != nil {
		return FxPass{}, &FxError{Message: "Could not reach Mozilla - " + err.Error()}
	}
	if status == 403 {
		// The answer to this is not the point and may not be JSON at all.
		_, _, _ = ask("POST", "/api/v1/fpn/activate")
		status, raw, err = ask("GET", "/api/v1/fpn/token")
		if err != nil {
			return FxPass{}, &FxError{Message: "Could not reach Mozilla - " + err.Error()}
		}
	}
	switch {
	case status == 429:
		return FxPass{}, &FxError{Message: "This Firefox account has used its 50 GB for the month.", Status: status}
	case status != 200:
		why := fmt.Sprintf("Mozilla's VPN service answered %d.", status)
		if status == 401 || status == 403 {
			why = fmt.Sprintf("Mozilla's VPN service answered %d - the sign-in was refused.", status)
		}
		return FxPass{}, &FxError{Message: why, Status: status}
	}
	var got struct {
		Token string `json:"token"`
	}
	_ = json.Unmarshal(raw, &got)
	if got.Token == "" {
		return FxPass{}, &FxError{Message: "Mozilla's VPN service sent no pass."}
	}
	return FxPass{Token: got.Token,
		Exp: FirefoxExpiresAt(fxClaims(got.Token), time.Now())}, nil
}

// -- the fleet ---------------------------------------------------------------

// FirefoxServer is one proxy worth writing.
type FirefoxServer struct {
	Country string // two letters
	Name    string // the country's name
	City    string
	Host    string
	Port    int
	Locked  bool
}

var cityLetters = regexp.MustCompile(`^[a-z]+`)

// fxCityCode is three letters for the filename, out of `kul98.m1...`; the
// catalogue wants exactly that many.
func fxCityCode(host string) string {
	letters := cityLetters.FindString(strings.ToLower(host))
	if letters == "" {
		letters = "xxx"
	}
	return (letters + "xxx")[:3]
}

// FirefoxServers is the published list, one entry per server worth writing.
//
// Mozilla marks most countries `locked`, which reads as paid-only, but a free
// account's pass was accepted by every one of them (all 33 answered on
// 2026-12-15), so they are kept. Quarantined servers are the ones Mozilla
// itself has taken out of rotation.
func FirefoxServers(ctx context.Context, timeout time.Duration) ([]FirefoxServer, error) {
	status, raw, err := Fetch(ctx, fxListHost, fxList, "GET",
		fxHeaders(nil), nil, timeout)
	if err != nil {
		return nil, &ApiError{Message: "Could not reach Mozilla - " + err.Error()}
	}
	if status != 200 {
		return nil, &ApiError{Code: status,
			Message: fmt.Sprintf("Mozilla's server list answered %d.", status)}
	}
	var body struct {
		Data []struct {
			Name   string `json:"name"`
			Code   string `json:"code"`
			Locked bool   `json:"locked"`
			Cities []struct {
				Name    string `json:"name"`
				Servers []struct {
					Hostname    string `json:"hostname"`
					Port        int    `json:"port"`
					Quarantined bool   `json:"quarantined"`
				} `json:"servers"`
			} `json:"cities"`
		} `json:"data"`
	}
	if err := json.Unmarshal(raw, &body); err != nil || body.Data == nil {
		return nil, &ApiError{Message: "Mozilla's server list was not in a shape this app knows."}
	}
	var out []FirefoxServer
	seen := map[string]bool{}
	for _, row := range body.Data {
		code := strings.ToLower(row.Code)
		if len(code) != 2 || code[0] < 'a' || code[0] > 'z' || code[1] < 'a' || code[1] > 'z' {
			continue // REC is a test pool, not a country
		}
		for _, city := range row.Cities {
			for _, s := range city.Servers {
				host := strings.ToLower(s.Hostname)
				if !strings.HasSuffix(host, fastlySuffix) || s.Quarantined || seen[host] {
					continue
				}
				seen[host] = true
				port := s.Port
				if port == 0 {
					port = FirefoxProxyPort
				}
				name := city.Name
				if name == "" {
					name = row.Name
				}
				out = append(out, FirefoxServer{Country: code, Name: row.Name,
					City: name, Host: host, Port: port, Locked: row.Locked})
			}
		}
	}
	if len(out) == 0 {
		return nil, &ApiError{Message: "Mozilla published no VPN servers this app can use."}
	}
	return out, nil
}

func firefoxConfigName(s FirefoxServer, ip string) string {
	return fmt.Sprintf("%s-%s%s%s_%s.ovpn", s.Country, fxCityCode(s.Host), fxMark, s.Host, ip)
}

// firefoxConfigText is a pinned config in the shape ReadConfig reads: the pin
// comment carries the name the certificate must serve, and the remote line
// the address and the proxy port.
func firefoxConfigText(s FirefoxServer, ip string) string {
	when := time.Now().Format("2006-01-02 15:04")
	return fmt.Sprintf("# pinned from Firefox VPN's server list on %s\n"+
		"#   %s -> %s\n"+
		"# Firefox VPN exit - an HTTPS proxy behind Fastly, reached on %d; this app never runs OpenVPN against it.\n"+
		"client\ndev tun\nproto tcp\nremote %s %d\n",
		when, s.Host, ip, s.Port, ip, s.Port)
}

func isFirefox(name string) bool { return strings.Contains(name, fxMark) }

// fxResolve is the address a server name answers on, or "". These names are
// Fastly's own and each has one address. Over DoH first, because on a phone
// the system resolver is the one thing not to trust; the system's own answer
// is the fallback, since a line where DoH is dead is the ordinary case.
func fxResolve(ctx context.Context, host string) string {
	// Through whatever is carrying traffic when something is: the phone's own
	// sockets are kept out of its tunnel, so a lookup made plainly would go
	// out on the very line that poisons these names.
	var client *http.Client
	if w := LiveWay(); w != nil {
		client = through(w, 8*time.Second)
	}
	got, err := Resolve(ctx, client, "cloudflare", host)
	if err == nil {
		for _, a := range got {
			if a.Is4() {
				return a.String()
			}
		}
	}
	addrs, err := net.DefaultResolver.LookupNetIP(ctx, "ip4", host)
	if err == nil {
		for _, a := range addrs {
			if a.Is4() && IsPublic(netip.Addr(a)) {
				return a.String()
			}
		}
	}
	return ""
}

// FirefoxMetaPath is the sidecar the picker reads city names from.
func FirefoxMetaPath() string { return filepath.Join(StateDir(), "firefox-meta.json") }

// LoadFirefoxMeta reads it, keyed by ConfigStem like the Windscribe notes.
func LoadFirefoxMeta() map[string]WsNote {
	out := map[string]WsNote{}
	b, err := os.ReadFile(FirefoxMetaPath())
	if err != nil {
		return out
	}
	_ = json.Unmarshal(b, &out)
	return out
}

// LoadNotes is every provider's published notes in one map.
func LoadNotes() map[string]WsNote {
	notes := LoadWindscribeMeta()
	for k, v := range LoadFirefoxMeta() {
		notes[k] = v
	}
	return notes
}

// WriteFirefoxConfigs makes the folder's Firefox exits exactly the published
// list, already pinned. Every `.fx.` file is this module's own, so one
// Mozilla no longer lists - or that has moved - is taken away; nothing else
// is touched. `lookup` is for tests.
func WriteFirefoxConfigs(ctx context.Context, dest string, timeout time.Duration,
	lookup func(context.Context, string) string) (folder string, total, countries, written, removed, unresolved int, err error) {

	if lookup == nil {
		lookup = fxResolve
	}
	fleet, err := FirefoxServers(ctx, timeout)
	if err != nil {
		return "", 0, 0, 0, 0, 0, err
	}
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return "", 0, 0, 0, 0, 0, err
	}

	type want struct {
		s  FirefoxServer
		ip string
	}
	ips := make([]string, len(fleet))
	var wg sync.WaitGroup
	gate := make(chan struct{}, 8)
	for i, s := range fleet {
		wg.Add(1)
		gate <- struct{}{}
		go func(i int, host string) {
			defer wg.Done()
			defer func() { <-gate }()
			one, cancel := context.WithTimeout(ctx, 8*time.Second)
			defer cancel()
			ips[i] = lookup(one, host)
		}(i, s.Host)
	}
	wg.Wait()

	wanted := map[string]want{}
	notes := map[string]WsNote{}
	for i, s := range fleet {
		if ips[i] == "" {
			unresolved++
			continue
		}
		name := firefoxConfigName(s, ips[i])
		wanted[BaseName(name)] = want{s, ips[i]}
		notes[ConfigStem(name)] = WsNote{City: s.City, Host: s.Host}
	}
	if len(wanted) == 0 {
		return "", 0, 0, 0, 0, unresolved, &ApiError{
			Message: "None of Mozilla's server names could be resolved from here. Connect Relay first, then try again."}
	}

	entries, _ := os.ReadDir(dest)
	have := map[string]bool{}
	for _, e := range entries {
		name := e.Name()
		if e.IsDir() || !strings.HasSuffix(name, ".ovpn") || !isFirefox(name) {
			continue
		}
		if _, ok := wanted[BaseName(name)]; ok {
			have[BaseName(name)] = true
			continue
		}
		if os.Remove(filepath.Join(dest, name)) == nil {
			removed++
		}
	}
	seenCountry := map[string]bool{}
	for name, w := range wanted {
		seenCountry[w.s.Country] = true
		if have[name] {
			continue
		}
		if os.WriteFile(filepath.Join(dest, name), []byte(firefoxConfigText(w.s, w.ip)), 0o644) == nil {
			written++
		}
	}

	if b, err := json.Marshal(notes); err == nil {
		_ = os.MkdirAll(StateDir(), 0o755)
		tmp := FirefoxMetaPath() + ".tmp"
		if os.WriteFile(tmp, b, 0o644) == nil {
			_ = os.Rename(tmp, FirefoxMetaPath())
		}
	}
	return dest, len(wanted), len(seenCountry), written, removed, unresolved, nil
}
