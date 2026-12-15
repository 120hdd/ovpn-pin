package core

// NordVPN, on a phone. A port of app/nordvpn.py, so where the two disagree
// the Python is the one that was measured.
//
// The transport is the same HTTPS proxy the other two providers run, with
// three differences that are why this file exists rather than a line in
// surfshark.go:
//
//   - The credential comes from a sign-in. NordVPN stopped taking an email
//     and password from anything but its own apps, so the account is reached
//     through an OAuth flow: the person signs in on NordVPN's own page in a
//     window, and what comes back is exchanged for a token, and the token for
//     the service credential the proxy takes. See NordBeginLogin/NordComplete.
//   - The proxy answers on 89, not 443, and its certificate serves
//     *.proxy.nordvpn.com - so the name checked is de1665.proxy.nordvpn.com,
//     not the de1665.nordvpn.com the list calls it. See ProxyPortFor.
//   - The list carries each server's address (station), fetched over TLS from
//     api.nordvpn.com, so the configs are written already pinned and there is
//     no pin step for Nord.

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"
)

const (
	nordAPI    = "https://api.nordvpn.com"
	nordHost   = "api.nordvpn.com"
	nordUA     = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
	nordDomain = "proxy.nordvpn.com"
	// NordProxyPort is where the Nord proxy answers - 89, not the 443 the
	// other two run on. ProxyPortFor hands it to the exit by provider.
	NordProxyPort = 89
	// nordStandard is the group an ordinary account's servers are in. The
	// list also carries legacy_dedicated_ip servers that list proxy_ssl and
	// answer 407 to any account without a Dedicated IP; writing them would
	// fill the race with exits that can only refuse.
	nordStandard = "legacy_standard"
	// How many servers of a city are kept, until the person says otherwise.
	// Three was a cap from when every probe signed in; nothing does now.
	nordPerCity = 10
	// The most a person can ask for. Nord lists about 5,100 for an ordinary
	// account across 225 cities, so no city has more than a few dozen.
	MaxNordPerCity = 500

	nordServersPath = "/v1/servers?limit=20000" +
		"&filters[servers_technologies][identifier]=proxy_ssl" +
		"&fields[servers.groups.identifier]" +
		"&fields[servers.hostname]&fields[servers.station]" +
		"&fields[servers.load]&fields[servers.status]" +
		"&fields[servers.locations.country.code]" +
		"&fields[servers.locations.country.name]" +
		"&fields[servers.locations.country.city.name]"
)

// nordMark is what tells a Nord config from the other two, the way `.ws.`
// marks Windscribe's. "de-ber.nv.de1665.proxy.nordvpn.com_1.2.3.4.ovpn".
const nordMark = ".nv."

var (
	nordHostname = regexp.MustCompile(`^([a-z]{2}(?:-[a-z]{2})?\d+)\.nordvpn\.com$`)
	nordIPv4     = regexp.MustCompile(`^\d{1,3}(?:\.\d{1,3}){3}$`)
	// What the success page and its Continue button carry.
	nordExchange = regexp.MustCompile(`exchange_token=([^&#\s]+)`)
)

// ProxyPortFor is the port a provider's proxy answers on: 89 for NordVPN, 443
// for everyone else. The one place the two differ at dial time.
func ProxyPortFor(provider string) int {
	switch provider {
	case "nordvpn":
		return NordProxyPort
	case "firefox":
		return FirefoxProxyPort
	}
	return ProxyPort
}

// nordCall is one request to the NordVPN API, by whichever route answers. A
// refusal (an HTTP status) is an answer and ends it; only a route that could
// not get an answer at all moves on to the next, which Fetch handles.
func nordCall(ctx context.Context, method, path string, body any, token string,
	timeout time.Duration) (json.RawMessage, error) {

	headers := map[string]string{"Accept": "application/json", "User-Agent": nordUA}
	var payload []byte
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		payload = b
		headers["Content-Type"] = "application/json"
	}
	if token != "" {
		headers["Authorization"] = "Basic " +
			base64.StdEncoding.EncodeToString([]byte("token:"+token))
	}

	status, answer, err := Fetch(ctx, nordHost, nordAPI+path, method, headers, payload, timeout)
	if err != nil {
		return nil, &ApiError{Message: "Could not reach NordVPN - " + err.Error()}
	}
	if status < 200 || status > 299 {
		return nil, &ApiError{
			Code:    status,
			Message: nordRefusal(status, answer, path),
		}
	}
	if len(answer) == 0 {
		return json.RawMessage("{}"), nil
	}
	return json.RawMessage(answer), nil
}

// nordRefusal is what a refusal says, in a sentence.
func nordRefusal(status int, body []byte, path string) string {
	said := ""
	var got struct {
		Errors  struct{ Message string `json:"message"` } `json:"errors"`
		Message string                                     `json:"message"`
	}
	if json.Unmarshal(body, &got) == nil {
		said = got.Errors.Message
		if said == "" {
			said = got.Message
		}
	}
	if status == 403 && said == "" {
		return "NordVPN turned this request away (403). Its API refuses some " +
			"lines - connect through another provider first, then try again."
	}
	short := strings.SplitN(path, "?", 2)[0]
	if said != "" {
		return fmt.Sprintf("NordVPN answered %d for %s: %s", status, short, said)
	}
	return fmt.Sprintf("NordVPN answered %d for %s.", status, short)
}

// -- signing in ------------------------------------------------------------

// nordPKCE is the pair the way Nord's own client makes it: the verifier is
// hex, and the challenge is the hex SHA-256 of the verifier's text.
func nordPKCE() (verifier, challenge string) {
	raw := make([]byte, 24)
	_, _ = rand.Read(raw)
	verifier = hex.EncodeToString(raw)
	sum := sha256.Sum256([]byte(verifier))
	return verifier, hex.EncodeToString(sum[:])
}

// NordLogin is what a sign-in in progress holds: the page to open, and what
// finishing it will need. The pair belongs to one sign-in, so it is handed
// back to the caller rather than kept here.
type NordLogin struct {
	URL      string `json:"url"`
	Attempt  string `json:"attempt"`
	Verifier string `json:"verifier"`
}

// NordBeginLogin asks NordVPN to start a sign-in: what to open in the window,
// and the attempt + verifier NordComplete will need.
func NordBeginLogin(ctx context.Context, timeout time.Duration) (NordLogin, error) {
	verifier, challenge := nordPKCE()
	raw, err := nordCall(ctx, "POST", "/v1/users/oauth/login", map[string]any{
		"challenge": challenge, "preferred_flow": "login", "redirect_flow": "default",
	}, "", timeout)
	if err != nil {
		return NordLogin{}, err
	}
	var got struct {
		RedirectURI string `json:"redirect_uri"`
		Attempt     string `json:"attempt"`
	}
	if json.Unmarshal(raw, &got) != nil || got.RedirectURI == "" || got.Attempt == "" {
		return NordLogin{}, &ApiError{Message: "NordVPN did not start a sign-in."}
	}
	return NordLogin{URL: got.RedirectURI, Attempt: got.Attempt, Verifier: verifier}, nil
}

// NordExchangeFrom is the exchange token out of whatever the sign-in ended on:
// the success page's address, the Continue button's nordvpn:// link, or the
// token on its own. Empty when there is none - including an error page, whose
// link is nordvpn://login?code=...&status=error.
func NordExchangeFrom(text string) string {
	text = strings.TrimSpace(text)
	if text == "" {
		return ""
	}
	if m := nordExchange.FindStringSubmatch(text); m != nil {
		if tok, err := url.QueryUnescape(m[1]); err == nil {
			return tok
		}
		return m[1]
	}
	// A bare token: long, and of one alphabet.
	if regexp.MustCompile(`^[A-Za-z0-9+/=_-]{40,200}$`).MatchString(text) {
		return text
	}
	return ""
}

// NordCredential is what a finished sign-in hands back: the service credential
// the proxy takes, and a name to file the account under.
type NordCredential struct {
	User     string `json:"user"`
	Password string `json:"password"`
	Email    string `json:"email"`
	Username string `json:"username"`
}

// NordComplete finishes a sign-in: the exchange token becomes a session token,
// the token becomes the service credential, and the token is spent again so it
// is not left as a login on the account.
func NordComplete(ctx context.Context, login NordLogin, exchangeToken string,
	timeout time.Duration) (NordCredential, error) {

	raw, err := nordCall(ctx, "POST", "/v1/users/oauth/token", map[string]any{
		"attempt": login.Attempt, "verifier": login.Verifier,
		"exchange_token": exchangeToken,
	}, "", timeout)
	if err != nil {
		return NordCredential{}, err
	}
	var tok struct {
		Token string `json:"token"`
	}
	if json.Unmarshal(raw, &tok) != nil || tok.Token == "" {
		return NordCredential{}, &ApiError{Message: "NordVPN finished the sign-in without a token."}
	}
	defer nordSignOut(ctx, tok.Token)

	credRaw, err := nordCall(ctx, "GET", "/v1/users/services/credentials", nil, tok.Token, timeout)
	if err != nil {
		return NordCredential{}, err
	}
	var cred struct {
		Username string `json:"username"`
		Password string `json:"password"`
	}
	if json.Unmarshal(credRaw, &cred) != nil || cred.Username == "" || cred.Password == "" {
		return NordCredential{}, &ApiError{Message: "NordVPN returned no service " +
			"credentials. Is there a NordVPN plan on this account?"}
	}

	out := NordCredential{User: cred.Username, Password: cred.Password}
	if whoRaw, err := nordCall(ctx, "GET", "/v1/users/current", nil, tok.Token, timeout); err == nil {
		var who struct {
			Username string `json:"username"`
			Email    string `json:"email"`
		}
		if json.Unmarshal(whoRaw, &who) == nil {
			out.Username, out.Email = who.Username, who.Email
		}
	}
	return out, nil
}

// nordSignOut spends the token. Best effort: a token left alive is a login
// listed on the account until it expires, and nothing here needs it again.
func nordSignOut(ctx context.Context, token string) {
	_, _ = nordCall(ctx, "POST", "/v1/users/oauth/logout", map[string]any{}, token, 10*time.Second)
}

// -- the fleet -------------------------------------------------------------

// NordServer is one proxy server, in this app's own vocabulary.
type NordServer struct {
	Country     string
	City        string
	Code        string
	CountryName string
	Hostname    string
	ProxyHost   string
	IP          string
	Load        *int
}

// NordServers is every proxy server Nord publishes for an ordinary account,
// least loaded first within each city, cut to perCity per city.
func NordServers(ctx context.Context, timeout time.Duration, perCity int) ([]NordServer, error) {
	perCity = CleanNordPerCity(perCity)
	if perCity == 0 {
		perCity = int(^uint(0) >> 1) // every server in each city
	}
	raw, err := nordCall(ctx, "GET", nordServersPath, nil, "", timeout)
	if err != nil {
		return nil, err
	}
	var body []struct {
		Hostname string `json:"hostname"`
		Station  string `json:"station"`
		Status   string `json:"status"`
		Load     *int   `json:"load"`
		Groups   []struct {
			Identifier string `json:"identifier"`
		} `json:"groups"`
		Locations []struct {
			Country struct {
				Code string `json:"code"`
				Name string `json:"name"`
				City struct {
					Name string `json:"name"`
				} `json:"city"`
			} `json:"country"`
		} `json:"locations"`
	}
	if json.Unmarshal(raw, &body) != nil {
		return nil, &ApiError{Message: "NordVPN returned something that is not a list of servers."}
	}

	var entries []NordServer
	pairs := map[[2]string]bool{}
	for _, s := range body {
		if s.Status != "" && s.Status != "online" {
			continue
		}
		standard := false
		for _, g := range s.Groups {
			if g.Identifier == nordStandard {
				standard = true
				break
			}
		}
		if !standard {
			continue
		}
		host := strings.ToLower(s.Hostname)
		m := nordHostname.FindStringSubmatch(host)
		if m == nil || !nordIPv4.MatchString(s.Station) {
			continue
		}
		if len(s.Locations) == 0 {
			continue
		}
		loc := s.Locations[0].Country
		code := strings.ToLower(loc.Code)
		city := loc.City.Name
		if len(code) != 2 || city == "" {
			continue
		}
		entries = append(entries, NordServer{
			Country: code, City: city, CountryName: loc.Name,
			Hostname: host, ProxyHost: m[1] + "." + nordDomain,
			IP: s.Station, Load: s.Load,
		})
		pairs[[2]string{code, city}] = true
	}

	keys := make([][2]string, 0, len(pairs))
	for k := range pairs {
		keys = append(keys, k)
	}
	codes := cityCodes(keys)

	sort.Slice(entries, func(i, j int) bool {
		a, b := entries[i], entries[j]
		if a.Country != b.Country {
			return a.Country < b.Country
		}
		if a.City != b.City {
			return a.City < b.City
		}
		an, bn := a.Load == nil, b.Load == nil
		if an != bn {
			return !an // a load that is known sorts before one that is not
		}
		if a.Load != nil && b.Load != nil && *a.Load != *b.Load {
			return *a.Load < *b.Load
		}
		return a.Hostname < b.Hostname
	})

	out := make([]NordServer, 0, len(entries))
	seen := map[[2]string]int{}
	for _, e := range entries {
		key := [2]string{e.Country, e.City}
		if seen[key] >= perCity {
			continue
		}
		seen[key]++
		e.Code = codes[key]
		out = append(out, e)
	}
	if len(out) == 0 {
		return nil, &ApiError{Message: "NordVPN published no proxy servers this app can file."}
	}
	return out, nil
}

// CleanNordPerCity is a per-city setting as it may be used: any number from 1,
// 0 for every server, and ten for anything that is not a number. Too many is
// taken as the most there is room for.
func CleanNordPerCity(n int) int {
	switch {
	case n < 0:
		return nordPerCity
	case n > MaxNordPerCity:
		return MaxNordPerCity
	}
	return n
}

func nordConfigName(s NordServer) string {
	return fmt.Sprintf("%s-%s%s%s_%s.ovpn", s.Country, s.Code, nordMark, s.ProxyHost, s.IP)
}

// nordConfigText is a pinned config in the shape ReadConfig reads: the pin
// comment carries the name the certificate must serve, and the remote line
// carries the address and the proxy port.
func nordConfigText(s NordServer) string {
	when := time.Now().Format("2006-01-02 15:04")
	return fmt.Sprintf("# pinned from NordVPN's server list on %s - api.nordvpn.com over TLS\n"+
		"#   %s -> %s\n"+
		"# NordVPN exit - this app talks to the proxy on %d and never runs OpenVPN against it.\n"+
		"client\ndev tun\nproto tcp\nremote %s %d\n",
		when, s.ProxyHost, s.IP, NordProxyPort, s.IP, NordProxyPort)
}

func isNord(name string) bool { return strings.Contains(name, nordMark) }

// WriteNordConfigs fetches the list and makes the folder's Nord exits exactly
// that list. Unlike the other two, every .nv. file is this module's own and is
// written already pinned, so a server Nord no longer lists is taken away.
func WriteNordConfigs(ctx context.Context, dest string, timeout time.Duration, perCity int) (
	folder string, total, countries, written, removed, kept int, err error) {

	fleet, err := NordServers(ctx, timeout, perCity)
	if err != nil {
		return "", 0, 0, 0, 0, 0, err
	}
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return "", 0, 0, 0, 0, 0, err
	}

	wanted := map[string]NordServer{}
	for _, s := range fleet {
		wanted[nordConfigName(s)] = s
	}

	entries, _ := os.ReadDir(dest)
	have := map[string]bool{}
	for _, e := range entries {
		name := e.Name()
		if e.IsDir() || !strings.HasSuffix(name, ".ovpn") || !isNord(name) {
			continue
		}
		stem := BaseName(name)
		if _, ok := wanted[stem]; ok {
			have[stem] = true
			continue
		}
		if os.Remove(filepath.Join(dest, name)) == nil {
			removed++
		}
	}

	seenCountry := map[string]bool{}
	for name, s := range wanted {
		seenCountry[s.Country] = true
		if have[name] {
			continue
		}
		if os.WriteFile(filepath.Join(dest, name), []byte(nordConfigText(s)), 0o644) == nil {
			written++
		}
	}

	return dest, len(fleet), len(seenCountry), written, removed, len(wanted) - written, nil
}
