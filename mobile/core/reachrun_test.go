package core

import (
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// The two kinds of run, with the network answered for.
//
// A run of CheckTLS signs in to nothing and needs no account. A run of
// CheckLogin signs in only to exits that answer a handshake - the ones found
// alive lately are believed, the rest are asked first - and never more than
// LoginPerProvider of a provider at once.

type reachWorld struct {
	mu                   sync.Mutex
	handshakes, signedIn []string
	inflight, peak       int32
}

func (w *reachWorld) install(t *testing.T, dead map[string]bool, noPing map[string]bool) {
	t.Helper()
	oldAsk, oldTLS, oldPing := askOne, tlsCheck, ping1
	t.Cleanup(func() { askOne, tlsCheck, ping1 = oldAsk, oldTLS, oldPing })
	ping1 = func(addr string, _ time.Duration) error {
		if noPing[addr] {
			return errors.New("no answer")
		}
		return nil
	}
	tlsCheck = func(s Server, _ time.Duration) (time.Duration, error) {
		w.mu.Lock()
		w.handshakes = append(w.handshakes, s.File)
		w.mu.Unlock()
		if dead[s.File] {
			return 0, errors.New("timed out")
		}
		return 20 * time.Millisecond, nil
	}
	askOne = func(s Server, _ Login, _ time.Duration) (time.Duration, error) {
		n := atomic.AddInt32(&w.inflight, 1)
		for {
			p := atomic.LoadInt32(&w.peak)
			if n <= p || atomic.CompareAndSwapInt32(&w.peak, p, n) {
				break
			}
		}
		time.Sleep(5 * time.Millisecond)
		atomic.AddInt32(&w.inflight, -1)
		w.mu.Lock()
		w.signedIn = append(w.signedIn, s.File)
		w.mu.Unlock()
		return 30 * time.Millisecond, nil
	}
}

func servers(provider string, n int) []Server {
	var out []Server
	for i := 0; i < n; i++ {
		name := provider + string(rune('a'+i))
		out = append(out, Server{Addr: "10.0.0." + string(rune('1'+i)), Name: name + ".example",
			File: name + ".ovpn", Provider: provider})
	}
	return out
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

func TestTLSRunSignsInToNothingAndNeedsNoAccount(t *testing.T) {
	SetDataDir(t.TempDir())
	EnsureDirs()
	pool := servers("surfshark", 4)
	w := &reachWorld{}
	w.install(t, map[string]bool{pool[2].File: true}, nil)

	reach := map[string]ReachRec{}
	tested, total, ok, _, _, err := TestReach(pool, Logins{}, reach, time.Second, 24,
		CheckTLS, nil, make(chan struct{}))
	if err != nil {
		t.Fatalf("a handshake run needs no credentials, got %v", err)
	}
	if len(w.signedIn) != 0 {
		t.Fatalf("signed in to %v", w.signedIn)
	}
	if total != 4 || tested != 4 || ok != 3 {
		t.Fatalf("tested %d of %d, %d alive", tested, total, ok)
	}
	if r := reach[pool[0].File]; r.Check != CheckTLS || !r.Answered() {
		t.Fatalf("record %+v", r)
	}
	if r := reach[pool[2].File]; r.Answered() || r.Why == "" {
		t.Fatalf("the dead one: %+v", r)
	}
}

func TestLoginRunSignsInOnlyToWhatIsAlive(t *testing.T) {
	SetDataDir(t.TempDir())
	EnsureDirs()
	pool := servers("surfshark", 5)
	w := &reachWorld{}
	// 0: found alive a minute ago, so believed. 1,2: never tested, 2 is dead.
	// 3: found dead a day ago and answers now. 4: answers nothing at all.
	w.install(t, map[string]bool{pool[2].File: true}, map[string]bool{pool[4].Addr: true})
	yes := true
	reach := map[string]ReachRec{
		pool[0].File: {OK: &yes, At: time.Now().Unix() - 60, Check: CheckTLS},
	}
	logins := Logins{"surfshark": {User: "u", Password: "p"}}

	_, total, ok, _, _, err := TestReach(pool, logins, reach, time.Second, 24,
		CheckLogin, nil, make(chan struct{}))
	if err != nil {
		t.Fatal(err)
	}
	if total != 5 {
		t.Fatalf("total %d", total)
	}
	if contains(w.handshakes, pool[0].File) {
		t.Fatal("the one found alive a minute ago was asked again")
	}
	for _, i := range []int{1, 2, 3} {
		if !contains(w.handshakes, pool[i].File) {
			t.Fatalf("exit %d was never handshaken", i)
		}
	}
	if contains(w.handshakes, pool[4].File) || contains(w.signedIn, pool[4].File) {
		t.Fatal("the one that never answered a ping was asked something")
	}
	if contains(w.signedIn, pool[2].File) {
		t.Fatal("signed in to a dead exit")
	}
	for _, i := range []int{0, 1, 3} {
		if !contains(w.signedIn, pool[i].File) {
			t.Fatalf("exit %d was alive and not signed in to: %v", i, w.signedIn)
		}
	}
	if ok != 3 {
		t.Fatalf("%d took the account", ok)
	}
	if r := reach[pool[1].File]; r.Check != CheckLogin {
		t.Fatalf("record %+v", r)
	}
}

func TestLoginRunNeedsAnAccountAndNeverMoreThanFourAtOnce(t *testing.T) {
	SetDataDir(t.TempDir())
	EnsureDirs()
	pool := servers("windscribe", 8)

	w := &reachWorld{}
	w.install(t, nil, nil)
	if _, _, _, _, _, err := TestReach(pool, Logins{}, map[string]ReachRec{}, time.Second, 24,
		CheckLogin, nil, make(chan struct{})); err == nil {
		t.Fatal("a login run with no account should refuse")
	}

	logins := Logins{"windscribe": {User: "u", Password: "p"}}
	if _, _, _, _, _, err := TestReach(pool, logins, map[string]ReachRec{}, time.Second, 24,
		CheckLogin, nil, make(chan struct{})); err != nil {
		t.Fatal(err)
	}
	if w.peak > LoginPerProvider {
		t.Fatalf("%d sign-ins at once to one provider", w.peak)
	}
	if len(w.signedIn) != 8 {
		t.Fatalf("signed in to %d of 8", len(w.signedIn))
	}
}
