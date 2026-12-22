package core

import (
	"context"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"
)

// From the user's server, an exit that answers and signs in can still carry
// nothing up: the line throttles upload per foreign exit IP. The bolt through
// the server asks each one for an upload, and one that crawls is written down
// as throttled, with what it carried (engine.py _carry_pass).

func TestFromTheServerAnExitThatAnswersMustAlsoCarry(t *testing.T) {
	SetDataDir(t.TempDir())
	EnsureDirs()
	t.Cleanup(func() { SetVantage("", nil) })
	SetVantage("relay-test", &straightWay{})

	pool := servers("surfshark", 3)
	w := &reachWorld{}
	w.install(t, nil, nil)
	old := carryOne
	t.Cleanup(func() { carryOne = old })
	var mu sync.Mutex
	var asked []string
	carryOne = func(s Server, _ Login, _ time.Duration) (float64, error) {
		mu.Lock()
		asked = append(asked, s.File)
		mu.Unlock()
		switch s.File {
		case pool[0].File:
			return 340 << 10, nil // carries
		case pool[1].File:
			return 0, context.DeadlineExceeded // crawls past the wait
		}
		return 12 << 10, nil // trickles
	}

	var phases []string
	reach := map[string]ReachRec{}
	_, _, ok, _, _, err := TestReach(pool, Logins{"surfshark": {"u", "p"}}, reach, time.Second, 12,
		CheckLogin, progressFunc(func(j string) {
			mu.Lock()
			phases = append(phases, j)
			mu.Unlock()
		}), make(chan struct{}))
	if err != nil {
		t.Fatal(err)
	}
	if len(asked) != 3 {
		t.Fatalf("asked %v to carry", asked)
	}
	if r := reach[pool[0].File]; !r.Answered() || r.Throttled || r.Up == nil || *r.Up != 340 {
		t.Fatalf("the one that carries: %+v", r)
	}
	for _, f := range []string{pool[1].File, pool[2].File} {
		r := reach[f]
		if r.Answered() || !r.Throttled || !strings.HasPrefix(r.Why, "throttled at your server") {
			t.Fatalf("%s should be throttled: %+v", f, r)
		}
	}
	if r := reach[pool[2].File]; r.Up == nil || *r.Up != 12 || !strings.Contains(r.Why, "12 KB/s") {
		t.Fatalf("what it did carry is not said: %+v", r)
	}
	if ok != 1 {
		t.Fatalf("%d counted alive, want the one that carries", ok)
	}
	saw := false
	for _, j := range phases {
		saw = saw || strings.Contains(j, `"phase":"carrying"`)
	}
	if !saw {
		t.Fatal("no carrying stage said to the window")
	}
	// The relay's store has it, so the list shows it.
	if r := LoadReach()[pool[1].File]; !r.Throttled {
		t.Fatalf("not on disk: %+v", r)
	}
}

func TestOnThisLineNothingIsAskedToCarry(t *testing.T) {
	SetDataDir(t.TempDir())
	EnsureDirs()
	SetVantage("", nil)
	pool := servers("surfshark", 2)
	w := &reachWorld{}
	w.install(t, nil, nil)
	old := carryOne
	t.Cleanup(func() { carryOne = old })
	carryOne = func(Server, Login, time.Duration) (float64, error) {
		return 0, errors.New("asked")
	}
	reach := map[string]ReachRec{}
	if _, _, ok, _, _, err := TestReach(pool, Logins{"surfshark": {"u", "p"}}, reach, time.Second, 12,
		CheckLogin, nil, make(chan struct{})); err != nil || ok != 2 {
		t.Fatalf("ok %d, err %v", ok, err)
	}
	// Nor from the server on Testing servers, which signs in to nothing.
	SetVantage("relay-test", &straightWay{})
	t.Cleanup(func() { SetVantage("", nil) })
	reach = map[string]ReachRec{}
	if _, _, ok, _, _, err := TestReach(pool, Logins{}, reach, time.Second, 12,
		CheckTLS, nil, make(chan struct{})); err != nil || ok != 2 {
		t.Fatalf("handshake run: ok %d, err %v", ok, err)
	}
}

type progressFunc func(string)

func (f progressFunc) OnReach(j string) { f(j) }
