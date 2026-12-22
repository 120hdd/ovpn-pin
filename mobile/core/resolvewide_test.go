package core

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

// A name is filled from the sources in order until it has as many addresses
// as were asked for: Cloudflare gives a Surfshark name two, and Google, asked
// as several regions, gives the rest (the desktop's quickpin).

type fakeDoh struct {
	mu    sync.Mutex
	asked []string // resolver/subnet per ask
}

func (f *fakeDoh) serve(resolver string, answer func(name, subnet string) (int, []string)) *httptest.Server {
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name, subnet := r.URL.Query().Get("name"), r.URL.Query().Get("edns_client_subnet")
		f.mu.Lock()
		f.asked = append(f.asked, resolver+"/"+subnet)
		f.mu.Unlock()
		status, ips := answer(name, subnet)
		var recs []string
		for _, ip := range ips {
			recs = append(recs, fmt.Sprintf(`{"type":1,"data":%q}`, ip))
		}
		fmt.Fprintf(w, `{"Status":%d,"Answer":[%s]}`, status, strings.Join(recs, ","))
	}))
}

func swapResolvers(t *testing.T, cf, g *httptest.Server) {
	t.Helper()
	old := Resolvers
	t.Cleanup(func() { Resolvers = old; cf.Close(); g.Close() })
	Resolvers = map[string][]string{"cloudflare": {cf.URL}, "google": {g.URL}}
}

func TestANameIsFilledFromEverySourceUpToTheCount(t *testing.T) {
	f := &fakeDoh{}
	cf := f.serve("cloudflare", func(string, string) (int, []string) {
		return 0, []string{"203.0.113.1", "203.0.113.2"}
	})
	region := map[string]string{"": "203.0.113.2", "5.160.0.0/16": "203.0.113.3",
		"46.4.0.0/16": "203.0.113.4", "8.8.8.0/24": "203.0.113.5"}
	g := f.serve("google", func(_, subnet string) (int, []string) {
		return 0, []string{region[subnet]}
	})
	swapResolvers(t, cf, g)

	got, err := ResolveWide(context.Background(), nil, PinSources, "de-fra.prod.surfshark.com", 4)
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 4 || got[0].String() != "203.0.113.1" || got[3].String() != "203.0.113.4" {
		t.Fatalf("got %v", got)
	}
	// Stopped once it had four: the US, Japan and the rest were not asked.
	if len(f.asked) != 4 {
		t.Fatalf("asked %v", f.asked)
	}

	// Two asked for: Cloudflare's answer is enough.
	f.asked = nil
	if got, _ := ResolveWide(context.Background(), nil, PinSources, "x", 2); len(got) != 2 || len(f.asked) != 1 {
		t.Fatalf("got %v after %v", got, f.asked)
	}
}

func TestAGoneNameIsNotAskedAgainEverywhere(t *testing.T) {
	f := &fakeDoh{}
	cf := f.serve("cloudflare", func(string, string) (int, []string) { return 3, nil })
	g := f.serve("google", func(string, string) (int, []string) { return 3, nil })
	swapResolvers(t, cf, g)
	_, err := ResolveWide(context.Background(), nil, PinSources, "gone.prod.surfshark.com", 4)
	if err == nil || !strings.Contains(err.Error(), "does not exist") || len(f.asked) != 1 {
		t.Fatalf("err %v after %v", err, f.asked)
	}
}

func TestAForgedAnswerIsTheErrorOnlyWhenNothingRealCame(t *testing.T) {
	f := &fakeDoh{}
	cf := f.serve("cloudflare", func(string, string) (int, []string) { return 0, []string{"10.10.34.35"} })
	g := f.serve("google", func(_, subnet string) (int, []string) {
		if subnet == "46.4.0.0/16" {
			return 0, []string{"203.0.113.9"}
		}
		return 0, []string{"10.10.34.35"}
	})
	swapResolvers(t, cf, g)
	got, err := ResolveWide(context.Background(), nil, PinSources, "a", 1)
	if err != nil || len(got) != 1 || got[0].String() != "203.0.113.9" {
		t.Fatalf("got %v, %v", got, err)
	}
	g2 := f.serve("google", func(string, string) (int, []string) { return 0, []string{"10.10.34.35"} })
	Resolvers["google"] = []string{g2.URL}
	defer g2.Close()
	if _, err := ResolveWide(context.Background(), nil, PinSources, "a", 1); !errors.Is(err, ErrForged) {
		t.Fatalf("all forged: %v", err)
	}
}
