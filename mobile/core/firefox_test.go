package core

import (
	"context"
	"errors"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// Firefox VPN: the parts that have to agree with app/firefox.py to the byte,
// and the one thing an exit must never do - send the wrong kind of credential.

// The header app/firefox.py makes for the same inputs. HAWK is a signature, so
// a single differing byte is a 401 from Mozilla and nothing else says why.
func TestHawkMatchesThePython(t *testing.T) {
	got, err := FirefoxHawk(strings.Repeat("ab", 32), "POST", "/v1/oauth/token",
		`{"a":1}`, time.Unix(1700000000, 0), "n0nc3")
	if err != nil {
		t.Fatal(err)
	}
	want := `Hawk id="d36adccff00b16274cd9be5aa570fd8fada54aa5413e6c902d25f656303b1ef6", ` +
		`ts="1700000000", nonce="n0nc3", hash="qKG2AtsqLMhIdy7+OrxWG0bU8wTDncYSW0gmNukAKpI=", ` +
		`mac="C8KXgwnPIZx5DSjiWylS/JlNcrR/h1U1UgUtEokosAA="`
	if got != want {
		t.Fatalf("\n got %s\nwant %s", got, want)
	}
	if _, err := FirefoxHawk("not hex", "GET", "/v1/x", "", time.Now(), ""); err == nil {
		t.Fatal("a session token that is not hex was signed with")
	}
}

func TestPassExpiryTrustsTheStatedLengthWhenTheClockDisagrees(t *testing.T) {
	claims := map[string]any{"exp": float64(1700000600), "nbf": float64(1700000000)}
	if got := FirefoxExpiresAt(claims, time.Unix(1700000010, 0)); got != 1700000600 {
		t.Fatalf("a clock that agrees: %d", got)
	}
	// This phone is an hour behind: the pass is good for its ten minutes from
	// the moment it arrived, not for the hour-and-ten that Mozilla's clock says.
	if got := FirefoxExpiresAt(claims, time.Unix(1700000000-3600, 0)); got != 1700000000-3600+600 {
		t.Fatalf("a clock that does not: %d", got)
	}
	if got := FirefoxExpiresAt(map[string]any{}, time.Now()); got != 0 {
		t.Fatalf("a pass with no times has an end: %d", got)
	}
}

func TestSessionIsReadOutOfThePagesStorage(t *testing.T) {
	tok := strings.Repeat("0f", 32)
	stored := `{"abc":{"email":"a@b.c","uid":"u1","sessionToken":"` + tok + `","verified":true}}`
	got, ok := FirefoxSessionFrom(stored)
	if !ok || got.Session != tok || got.Email != "a@b.c" || got.UID != "u1" || !got.Verified {
		t.Fatalf("%+v %v", got, ok)
	}
	unconfirmed := `{"abc":{"sessionToken":"` + tok + `","verified":false}}`
	if got, _ := FirefoxSessionFrom(unconfirmed); got.Verified {
		t.Fatal("an account still waiting for its code reads as confirmed")
	}
	// Under a name the page has changed: the token is still found by shape.
	if got, ok := FirefoxSessionFrom(`junk "sessionToken": "` + tok + `" junk`); !ok || got.Session != tok {
		t.Fatalf("%+v %v", got, ok)
	}
	if _, ok := FirefoxSessionFrom(`{"abc":{"sessionToken":"short"}}`); ok {
		t.Fatal("a token of the wrong shape was taken")
	}
	if _, ok := FirefoxSessionFrom(""); ok {
		t.Fatal("nothing was taken for an account")
	}
}

func TestFirefoxConfigReadsBackAndIsTheirs(t *testing.T) {
	s := FirefoxServer{Country: "de", City: "Munich", Host: "muc139.m1.fastly-masque.net", Port: 2499}
	name := firefoxConfigName(s, "23.235.42.8")
	if name != "de-muc.fx.muc139.m1.fastly-masque.net_23.235.42.8.ovpn" {
		t.Fatal(name)
	}
	if providerOf(name) != "firefox" || ProxyPortFor("firefox") != 2499 {
		t.Fatalf("%s %d", providerOf(name), ProxyPortFor("firefox"))
	}
	if providerOf("de-ber.nv.de1.proxy.nordvpn.com_1.2.3.4.ovpn") != "nordvpn" ||
		providerOf("de-fra.prod.surfshark.com.ovpn") != "surfshark" {
		t.Fatal("the others are no longer told apart")
	}
	path := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(path, []byte(firefoxConfigText(s, "23.235.42.8")), 0o644); err != nil {
		t.Fatal(err)
	}
	got, err := ReadConfig(path)
	if err != nil || got.Addr != "23.235.42.8" || got.Name != s.Host {
		t.Fatalf("%+v %v", got, err)
	}
}

// What Fastly needs and nobody else should get: a name on the handshake and
// HTTP/1.1, for its exits only.
func TestOnlyMozillasExitsAnnounceAName(t *testing.T) {
	if !NewExit("1.2.3.4", "muc139.m1.fastly-masque.net", FirefoxBearer, "p").behindFastly() {
		t.Fatal("a Mozilla exit would be dialled without its name")
	}
	for _, other := range []string{"de1.prod.surfshark.com", "de1665.proxy.nordvpn.com", ""} {
		if NewExit("1.2.3.4", other, "u", "p").behindFastly() {
			t.Fatalf("%q would announce its name", other)
		}
	}
}

func selfSigned(t *testing.T) tls.Certificate {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tpl := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "x"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour)}
	der, err := x509.CreateCertificate(rand.Reader, tpl, tpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

// The credential on the wire: Basic for the providers that have a password,
// Bearer for Mozilla's, and the newest pass rather than the one the exit was
// made with - a tunnel that has been up for an hour is on its sixth.
func TestTheCredentialOnTheWire(t *testing.T) {
	ln, err := tls.Listen("tcp", "127.0.0.1:0", &tls.Config{Certificates: []tls.Certificate{selfSigned(t)}})
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	var mu sync.Mutex
	var heads []string
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				buf := make([]byte, 4096)
				n, _ := c.Read(buf)
				mu.Lock()
				heads = append(heads, string(buf[:n]))
				mu.Unlock()
				_, _ = c.Write([]byte("HTTP/1.1 200 Connection established\r\n\r\n"))
			}(c)
		}
	}()

	ask := func(e *Exit) string {
		conn, err := tls.Dial("tcp", ln.Addr().String(), &tls.Config{InsecureSkipVerify: true})
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close()
		if _, err := e.connect(conn, "example.com:443"); err != nil {
			t.Fatal(err)
		}
		mu.Lock()
		defer mu.Unlock()
		return heads[len(heads)-1]
	}

	t.Cleanup(func() { SetFirefoxPass("") })
	if got := ask(NewExit("x", "y", "bob", "pw")); !strings.Contains(got, "Proxy-Authorization: Basic Ym9iOnB3\r\n") {
		t.Fatalf("a password provider: %q", got)
	}
	fx := NewExit("x", "muc.m1.fastly-masque.net", FirefoxBearer, "first")
	if got := ask(fx); !strings.Contains(got, "Proxy-Authorization: Bearer first\r\n") {
		t.Fatalf("Mozilla's, the pass it was made with: %q", got)
	}
	SetFirefoxPass("renewed")
	if got := ask(fx); !strings.Contains(got, "Proxy-Authorization: Bearer renewed\r\n") {
		t.Fatalf("Mozilla's, after a renewal: %q", got)
	}
}

// The real thing, off by default: a Mozilla exit on this line must complete
// the handshake under its own name with the one extra root, and refuse a pass
// that is not one with a 407 rather than a TLS error. Run with RELAY_LIVE=1.
func TestLiveFastlyExitAnswersAndRefusesABadPass(t *testing.T) {
	if os.Getenv("RELAY_LIVE") == "" {
		t.Skip("set RELAY_LIVE=1 to ask a real Mozilla exit")
	}
	host := "us.m1.fastly-masque.net"
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	ip := fxResolve(ctx, host)
	if ip == "" {
		t.Skip("could not resolve " + host)
	}
	e := NewExit(ip, host, FirefoxBearer, "not-a-pass")
	e.Port = FirefoxProxyPort
	// Mozilla answers a pass that is not a JWT with 400, and a well-formed
	// one it does not accept with 407. Either is the exit speaking, which is
	// what proves the handshake, the name and the root were all right.
	if _, _, err := e.Open("example.com:443", 8*time.Second); err == nil ||
		!(err.Error() == REFUSED || errors.Is(err, ErrTargetRefused)) {
		t.Fatalf("a bad pass: %v", err)
	} else {
		t.Logf("a bad pass is answered: %v", err)
	}
	if took, err := TLSCheck(Server{Addr: ip, Name: host, Provider: "firefox"}, 8*time.Second); err != nil {
		t.Fatalf("handshake: %v", err)
	} else {
		t.Logf("handshake with %s (%s) took %s", host, ip, took)
	}
}

// The published list, for real: every server written already pinned, readable
// by the same ReadConfig the race uses, and a second run changes nothing.
func TestLiveFleetIsWrittenPinned(t *testing.T) {
	if os.Getenv("RELAY_LIVE") == "" {
		t.Skip("set RELAY_LIVE=1 to fetch Mozilla's real list")
	}
	SetDataDir(t.TempDir())
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	dest := PinnedDir()
	_, total, countries, written, _, unresolved, err := WriteFirefoxConfigs(ctx, dest, 20*time.Second, nil)
	if err != nil {
		t.Skipf("could not fetch from here: %v", err)
	}
	t.Logf("%d servers, %d countries, %d written, %d unresolved", total, countries, written, unresolved)
	if total < 10 || written != total {
		t.Fatalf("total %d written %d", total, written)
	}
	cat, err := Scan(dest)
	if err != nil || len(cat.Servers()) != total {
		t.Fatalf("%v scanned %d of %d", err, len(cat.Servers()), total)
	}
	for _, s := range cat.Servers() {
		if s.Provider != "firefox" || !strings.HasSuffix(s.Name, fastlySuffix) {
			t.Fatalf("%+v", s)
		}
	}
	_, _, _, again, removed, _, err := WriteFirefoxConfigs(ctx, dest, 20*time.Second, nil)
	if err != nil || again != 0 || removed != 0 {
		t.Fatalf("a second run: wrote %d, removed %d, %v", again, removed, err)
	}
	if got := LoadFirefoxMeta(); len(got) != total {
		t.Fatalf("notes for %d of %d", len(got), total)
	}
}
