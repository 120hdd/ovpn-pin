package core

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"
)

func withAsk(t *testing.T, f func(Server) error) {
	was := askExit
	askExit = func(s Server, _ Login, _ time.Duration) (time.Duration, error) { return 0, f(s) }
	t.Cleanup(func() { askExit = was })
}

func pool(n int, provider string) []Server {
	out := make([]Server, n)
	for i := range out {
		out[i] = Server{Addr: "192.0.2." + string(rune('a'+i)), Name: "x", Provider: provider,
			File: provider + string(rune('a'+i))}
	}
	return out
}

var both = Logins{"surfshark": {User: "u", Password: "p"}, "windscribe": {User: "u", Password: "p"}}

func TestEveryExitSaying407IsTheAccount(t *testing.T) {
	withAsk(t, func(Server) error { return errors.New("Get x: " + REFUSED) })
	_, err := Race(context.Background(), pool(6, "windscribe"), both, time.Second, 4, nil)
	var r *RefusedError
	if !errors.As(err, &r) {
		t.Fatalf("got %v, want a RefusedError", err)
	}
	if got := err.Error(); got != "credentials-refused: 6 of 6 Windscribe exits turned this account away" {
		t.Fatalf("said %q", got)
	}
	if p := r.Providers(); len(p) != 1 || p[0] != "windscribe" {
		t.Fatalf("providers %v", p)
	}
}

// Timeouts from the line are not evidence about the account: with most of
// them silent, it is the line, as it always was.
func TestMostlyTimeoutsStayAllRefused(t *testing.T) {
	n := 0
	withAsk(t, func(Server) error {
		n++
		if n <= 2 {
			return errors.New(REFUSED)
		}
		return errors.New("i/o timeout")
	})
	_, err := Race(context.Background(), pool(8, "surfshark"), both, time.Second, 1, nil)
	if !errors.Is(err, ErrAllRefused) {
		t.Fatalf("got %v, want all-refused", err)
	}
}

func TestOneExitTakingItWins(t *testing.T) {
	withAsk(t, func(s Server) error {
		if s.File == "surfsharkc" {
			return nil
		}
		return errors.New(REFUSED)
	})
	w, err := Race(context.Background(), pool(6, "surfshark"), both, time.Second, 1, nil)
	if err != nil || w.Server.File != "surfsharkc" {
		t.Fatalf("got %v %v", w, err)
	}
}

func TestBothProvidersAreNamed(t *testing.T) {
	withAsk(t, func(Server) error { return errors.New(REFUSED) })
	_, err := Race(context.Background(), append(pool(3, "surfshark"), pool(3, "windscribe")...),
		both, time.Second, 2, nil)
	if err == nil || !strings.Contains(err.Error(), "Surfshark and Windscribe exits") {
		t.Fatalf("said %v", err)
	}
}
