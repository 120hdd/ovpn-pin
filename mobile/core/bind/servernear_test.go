package relay

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// A hand-picked exit that answers the server and carries nothing up is
// replaced by its provider's nearest that does - same city, then same
// country - and the result says which was picked and where the other was
// found (the desktop's _relay_near).

func pinnedFolder(t *testing.T, names ...string) string {
	t.Helper()
	dir := t.TempDir()
	for _, n := range names {
		host, rest, _ := strings.Cut(n, "_tcp_")
		ip := strings.TrimSuffix(rest, ".ovpn")
		body := "# " + host + " -> " + ip + "\nremote " + ip + " 1443\n"
		if err := os.WriteFile(filepath.Join(dir, n), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

const (
	pickedFile = "de-fra.prod.surfshark.com_tcp_10.0.0.1.ovpn"
	cityFile   = "de-fra.prod.surfshark.com_tcp_10.0.0.2.ovpn"
	otherCity  = "de-ber.prod.surfshark.com_tcp_10.0.0.3.ovpn"
	abroad     = "fr-par.prod.surfshark.com_tcp_10.0.0.4.ovpn"
)

func nearWorld(t *testing.T, carries map[string]bool) (*Client, *[][]string) {
	t.Helper()
	core.SetDataDir(t.TempDir())
	core.EnsureDirs()
	c := NewClient("u", "p")
	if err := c.ScanFolder(pinnedFolder(t, pickedFile, cityFile, otherCity, abroad)); err != nil {
		t.Fatal(err)
	}
	asked := &[][]string{}
	old := bestFrom
	t.Cleanup(func() { bestFrom = old })
	bestFrom = func(_ serverExitRun, cands []core.Server, _ int) (*Result, error) {
		*asked = append(*asked, files(cands))
		for _, s := range cands {
			if carries[s.File] {
				return &Result{Addr: s.Addr, Name: s.Name, File: s.File, Provider: s.Provider, TookMs: 300}, nil
			}
		}
		return nil, &throttledErr{errors.New("nothing went up")}
	}
	return c, asked
}

func pick(c *Client, file string) (*Result, error) {
	return c.BestServerExit(&ServerConfig{Domain: "relay.example"}, "api", "file:"+file,
		"u", "p", "", "", "", "", 6, 4000)
}

func TestAHandPickThatCarriesIsKept(t *testing.T) {
	c, asked := nearWorld(t, map[string]bool{pickedFile: true})
	r, err := pick(c, pickedFile)
	if err != nil || r.File != pickedFile || r.From != "" || r.Near != "" {
		t.Fatalf("got %+v, %v", r, err)
	}
	if len(*asked) != 1 {
		t.Fatalf("asked %v", *asked)
	}
}

func TestAThrottledHandPickIsSwappedForOneInTheSameCity(t *testing.T) {
	c, asked := nearWorld(t, map[string]bool{cityFile: true, otherCity: true})
	r, err := pick(c, pickedFile)
	if err != nil {
		t.Fatal(err)
	}
	if r.File != cityFile || r.Near != "in the same city" || !strings.Contains(r.From, "10.0.0.1") {
		t.Fatalf("got %+v", r)
	}
	if len(*asked) != 2 || strings.Join((*asked)[1], ",") != cityFile {
		t.Fatalf("the city was not asked first, alone: %v", *asked)
	}
}

func TestThenTheSameCountryAndNeverAbroad(t *testing.T) {
	c, asked := nearWorld(t, map[string]bool{otherCity: true, abroad: true})
	r, err := pick(c, pickedFile)
	if err != nil {
		t.Fatal(err)
	}
	if r.File != otherCity || r.Near != "in the same country" {
		t.Fatalf("got %+v", r)
	}
	for _, round := range *asked {
		for _, f := range round {
			if f == abroad {
				t.Fatalf("looked abroad: %v", *asked)
			}
		}
	}
}

func TestNothingNearbyCarryingIsAnErrorThatSaysSo(t *testing.T) {
	c, _ := nearWorld(t, map[string]bool{abroad: true})
	_, err := pick(c, pickedFile)
	if err == nil || !strings.Contains(err.Error(), "no other one nearby") {
		t.Fatalf("got %v", err)
	}
}

func TestACountryPickIsNeverSwapped(t *testing.T) {
	c, asked := nearWorld(t, nil)
	_, err := c.BestServerExit(&ServerConfig{Domain: "relay.example"}, "api", "de",
		"u", "p", "", "", "", "", 6, 4000)
	var thr *throttledErr
	if !errors.As(err, &thr) || len(*asked) != 1 {
		t.Fatalf("got %v after %v", err, *asked)
	}
}
