package core

import (
	"os"
	"path/filepath"
	"testing"
)

// The parts of the Nord module that run with no network: reading an exchange
// token out of where a sign-in window ends, and writing a config the rest of
// the app reads back the same way it reads Surfshark's and Windscribe's.

func TestNordExchangeFrom(t *testing.T) {
	cases := []struct {
		name string
		in   string
		want string
	}{
		{"callback url", "nordvpn://login?exchange_token=abc123&status=success", "abc123"},
		{"https success page", "https://nordvpn.com/connect/login/?exchange_token=TOK-9&other=1", "TOK-9"},
		{"percent escaped", "nordvpn://login?exchange_token=a%2Bb%2Fc%3D", "a+b/c="},
		{"bare token", "ZmFrZXRva2VuZmFrZXRva2VuZmFrZXRva2VuZmFrZXRva2Vu", "ZmFrZXRva2VuZmFrZXRva2VuZmFrZXRva2VuZmFrZXRva2Vu"},
		{"trimmed", "  nordvpn://login?exchange_token=xyz  ", "xyz"},
		{"error page has none", "nordvpn://login?code=12&status=error", ""},
		{"empty", "", ""},
		{"not a token", "signed in, you can close this window", ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := NordExchangeFrom(c.in); got != c.want {
				t.Errorf("NordExchangeFrom(%q) = %q, want %q", c.in, got, c.want)
			}
		})
	}
}

func sampleNordServer() NordServer {
	return NordServer{
		Country: "de", City: "Berlin", Code: "ber", CountryName: "Germany",
		Hostname: "de1665.nordvpn.com", ProxyHost: "de1665." + nordDomain,
		IP: "203.0.113.7",
	}
}

func TestNordConfigName(t *testing.T) {
	name := nordConfigName(sampleNordServer())

	// The catalogue must file it as NordVPN, and read the two-letter country
	// and three-letter city off the name the same way it does the others.
	if got := providerOf(name); got != "nordvpn" {
		t.Errorf("providerOf(%q) = %q, want nordvpn", name, got)
	}
	if m := configName.FindStringSubmatch(name); m == nil {
		t.Errorf("configName did not match %q", name)
	} else {
		if m[2] != "de" {
			t.Errorf("country = %q, want de", m[2])
		}
		if m[3] != "ber" {
			t.Errorf("city = %q, want ber", m[3])
		}
	}
	if !isNord(name) {
		t.Errorf("isNord(%q) = false", name)
	}
}

func TestNordConfigTextReadsBack(t *testing.T) {
	s := sampleNordServer()
	dir := t.TempDir()
	path := filepath.Join(dir, nordConfigName(s))
	if err := os.WriteFile(path, []byte(nordConfigText(s)), 0o644); err != nil {
		t.Fatal(err)
	}

	got, err := ReadConfig(path)
	if err != nil {
		t.Fatalf("ReadConfig: %v", err)
	}
	// The pin comment carries the certificate name - the proxy host, not the
	// de1665.nordvpn.com the list calls it - and the remote line the address.
	if got.Name != s.ProxyHost {
		t.Errorf("Name = %q, want %q", got.Name, s.ProxyHost)
	}
	if got.Addr != s.IP {
		t.Errorf("Addr = %q, want %q", got.Addr, s.IP)
	}

	// And the port the exit must dial is Nord's 89, by provider.
	if got := ProxyPortFor("nordvpn"); got != NordProxyPort {
		t.Errorf("ProxyPortFor(nordvpn) = %d, want %d", got, NordProxyPort)
	}
	if got := ProxyPortFor("surfshark"); got != ProxyPort {
		t.Errorf("ProxyPortFor(surfshark) = %d, want %d", got, ProxyPort)
	}
}

func TestNordPerCityIsAnyNumberAndZeroIsAll(t *testing.T) {
	for in, want := range map[int]int{0: 0, 1: 1, 7: 7, 10: 10, 250: 250, 500: 500, 501: 500, 99999: 500, -1: 10, -50: 10} {
		if got := CleanNordPerCity(in); got != want {
			t.Errorf("CleanNordPerCity(%d) = %d, want %d", in, got, want)
		}
	}
}
