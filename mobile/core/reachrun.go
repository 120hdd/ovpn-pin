package core

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Asking every exit whether it answers, and keeping what it said.
//
// This is the thing the app could never say. An exit filtered on this line
// looks exactly like one that is merely slow, and the only way to tell them
// apart is to ask - so the answer was always "try connecting and see", which
// spends the same time and throws the finding away.
//
// engine.py's test_reach, ported rather than reinvented: same two passes,
// same second look, same record shape on disk, so a phone and a desktop
// reading the same folder agree about what was measured.

// ReachProgress is how a run says where it has got to.
//
// One JSON string rather than a shape, for the reason everything else here
// crosses as JSON: gomobile carries no maps, and the page parses the payload
// either way. Called from whichever goroutine finished a probe, so an
// implementation that touches a view has to post the work itself.
type ReachProgress interface {
	OnReach(json string)
}

// A run at a time. The page disables its own button, but a second run started
// some other way would have two sets of workers writing one file.
var reachRunning atomic.Bool

// ErrReachBusy is a second run asked for while one is going.
var ErrReachBusy = errors.New("busy")

// How a run asks, and what it signs in to.
//
// Two kinds, because there are two questions and they cost different things.
// CheckTLS is "is it alive on this line": a ping and a TLS handshake, nothing
// signed in to, so it can be run over the whole list as often as it is wanted
// and counts against no account. CheckLogin is the real ping - the credentials
// are sent - and it is asked only of exits already known to be alive, a few
// of each provider at a time, because every one of those is a sign-in.
const (
	CheckTLS   = "tls"
	CheckLogin = "login"
)

// The upload a real ping through the server asks of each exit that took the
// account, how long it is given, and the least that counts as carrying
// (engine.py CARRY, CARRY_WAIT, CARRY_MIN).
//
// From a server in Iran the line throttles upload per foreign exit IP: an
// exit can answer the handshake and the sign-in from there, green in the
// list, and then carry 0 KB/s up. Nothing short of an upload shows it, so the
// bolt asks for one and an exit that crawls is written down as throttled.
const (
	CarrySize = 128 << 10
	CarryWait = 6 * time.Second
	CarryMin  = 32 << 10
)

// How long a finding that an exit is alive is believed, by a run that would
// otherwise have to ask again before signing in to it.
const AliveFor = 6 * time.Hour

// Most sign-ins to one provider at a time in a login run.
const LoginPerProvider = 4

// Most handshakes to one provider at a time.
const handshakePerProvider = 12

// The second look at the ones that did not answer: how many at once, how long
// each is waited for, and how long the whole of it may take.
const (
	secondLookWidth  = 12
	secondLookWait   = 2500 * time.Millisecond
	secondLookBudget = 25 * time.Second
)

// What a run asks of the network, as variables so a test can answer for it.
// Each goes through the user's server when that is the vantage (vantage.go):
// then the time, the handshake and the sign-in are the server's.
var (
	askOne = func(s Server, l Login, timeout time.Duration) (time.Duration, error) {
		return askExitThrough(s, l, timeout, reachVia())
	}
	tlsCheck = func(s Server, timeout time.Duration) (time.Duration, error) {
		return tlsCheckThrough(s, timeout, reachVia())
	}
	// carryOne is how fast an exit carries an upload, through the server
	// (only asked with one as the vantage): the desktop's carry_exit.
	carryOne = func(s Server, l Login, timeout time.Duration) (float64, error) {
		e := NewExit(s.Addr, s.Name, l.User, l.Password)
		e.Port = ProxyPortFor(s.Provider)
		e.Via = reachVia()
		return UploadRate(e, CarrySize, timeout)
	}
	ping1 = func(addr string, timeout time.Duration) error {
		if via := reachVia(); via != nil {
			return helloThrough(via, addr, timeout)
		}
		conn, err := (&net.Dialer{Timeout: timeout}).DialContext(
			context.Background(), "tcp", net.JoinHostPort(addr, "443"))
		if err == nil {
			conn.Close()
		}
		return err
	}
)

// TLSCheck is whether an exit completes a handshake: alive on this line, with
// the certificate it was pinned as. Nothing is signed in to - no CONNECT, no
// credentials - so it cannot count against an account.
func TLSCheck(s Server, timeout time.Duration) (time.Duration, error) {
	return tlsCheckThrough(s, timeout, nil)
}

// TLSCheckThrough is TLSCheck with the exit dialled through via (nil:
// straight), so the handshake is the far end's.
func TLSCheckThrough(s Server, timeout time.Duration, via Way) (time.Duration, error) {
	return tlsCheckThrough(s, timeout, via)
}

func tlsCheckThrough(s Server, timeout time.Duration, via Way) (time.Duration, error) {
	e := NewExit(s.Addr, s.Name, "", "")
	e.Port = ProxyPortFor(s.Provider)
	e.Via = via
	started := time.Now()
	conn, err := e.Dial(timeout)
	if err != nil {
		if via != nil {
			return 0, atServer(err)
		}
		return 0, err
	}
	conn.Close()
	return time.Since(started), nil
}

// A cap on how many of one provider are asked at once.
type providerGate struct {
	n    int
	mu   sync.Mutex
	sems map[string]chan struct{}
}

func newProviderGate(n int) *providerGate {
	return &providerGate{n: n, sems: map[string]chan struct{}{}}
}

// enter takes a place for this server's provider and returns the way back.
func (g *providerGate) enter(s Server) func() {
	if g == nil || g.n <= 0 {
		return func() {}
	}
	g.mu.Lock()
	sem, ok := g.sems[s.Provider]
	if !ok {
		sem = make(chan struct{}, g.n)
		g.sems[s.Provider] = sem
	}
	g.mu.Unlock()
	sem <- struct{}{}
	return func() { <-sem }
}

// TestReach asks a pool of exits whether they answer, and writes down what
// they said.
//
// engine.py's test_reach, ported: the same stages, the same second look, the
// same records on disk, so a phone and a desktop agree about what was
// measured. In order: a ping of every address; a second, narrow and bounded
// look at the ones that did not answer; and then, by `check`, either a TLS
// handshake of each that answered (CheckTLS) or - for the real ping - the
// handshake for those not found alive lately and then a sign-in to the ones
// that are (CheckLogin).
//
// Blocking. The caller runs it off its own thread and stops it with Cancel.
func TestReach(
	pool []Server, logins Logins, reach map[string]ReachRec,
	timeout time.Duration, width int, check string, p ReachProgress,
	cancel <-chan struct{},
) (tested, total, ok, refused int, cancelled bool, err error) {

	if len(pool) == 0 {
		return 0, 0, 0, 0, false, ErrNoServers
	}
	login := check != CheckTLS
	if login {
		pool, err = logins.Keep(pool)
		if err != nil {
			return 0, 0, 0, 0, false, err
		}
	}
	if width <= 0 {
		width = 12
	}
	if reach == nil {
		reach = map[string]ReachRec{}
	}

	if !reachRunning.CompareAndSwap(false, true) {
		return 0, 0, 0, 0, false, ErrReachBusy
	}
	defer reachRunning.Store(false)

	var mu sync.Mutex
	stopped := func() bool {
		select {
		case <-cancel:
			return true
		default:
			return false
		}
	}
	say := func(json string) {
		if p != nil {
			p.OnReach(json)
		}
	}
	write := func(file string, rec ReachRec) {
		mu.Lock()
		reach[file] = rec
		mu.Unlock()
	}

	// What each exit was last found to be, before this run writes over it: a
	// login run skips the handshake for the ones just found alive.
	mu.Lock()
	before := make(map[string]ReachRec, len(reach))
	for k, v := range reach {
		before[k] = v
	}
	mu.Unlock()

	total = len(pool)
	say(reachEvent{Phase: "testing", Total: total, Login: login}.json())

	// -- does anything answer at the address at all ---------------------------

	answered, missed := ping(pool, reach, timeout, max(width, 24), say, stopped, write, total, 0)
	SaveReach(copyReach(&mu, reach))

	// A second look at the ones that did not, quietly and narrowly.
	//
	// Measured, and the reason this exists. A run over 389 addresses left 94
	// recorded as "timed out" - and every one of those, probed on its own a
	// minute later, answered in about 90ms. So what the first run wrote down
	// was not a property of those addresses: it was a moment on the line, and
	// this line is one where a few hundred new connections in a burst get some
	// of them dropped. That matters because the answer is kept: "no answer"
	// takes an exit out of the ordering until somebody tests again.
	//
	// Bounded, because it was not: on a line that drops a few hundred of two
	// thousand, six at a time with the full wait was minutes in which the
	// screen said "2141 of 2141" and nothing moved. Twelve at a time, a short
	// wait and a budget; what has not been asked again by then stands as the
	// first pass left it. Once only - an address that will not answer twice is
	// being kept from us, and a third ask is a slower run rather than a truer
	// one.
	if len(missed) > 0 && !stopped() {
		say(reachEvent{Phase: "pinging", Done: total, Total: total,
			Again: len(missed)}.json())
		back := secondLook(missed, reach, timeout, say, stopped, write, total)
		answered = append(answered, back...)
		SaveReach(copyReach(&mu, reach))
	}

	// -- and then the handshake, or the sign-in -------------------------------

	if login {
		answered = aliveFirst(answered, before, reach, &mu, timeout, width, say, stopped, write)
	}
	per := handshakePerProvider
	if login {
		per = LoginPerProvider
	}
	gate := newProviderGate(per)
	wide := make(chan struct{}, width)

	var done int64
	var wg sync.WaitGroup
	for _, s := range answered {
		if stopped() {
			break
		}
		wg.Add(1)
		go func(s Server) {
			defer wg.Done()
			wide <- struct{}{}
			defer func() { <-wide }()
			leave := gate.enter(s)
			defer leave()
			if stopped() {
				return
			}

			mu.Lock()
			rec := reach[s.File]
			mu.Unlock()

			var took time.Duration
			var err error
			if login {
				l, have := logins.For(s)
				if !have {
					return
				}
				took, err = askOne(s, l, timeout)
				rec.Check = CheckLogin
			} else {
				took, err = tlsCheck(s, timeout)
				rec.Check = CheckTLS
			}
			yes := err == nil
			rec.OK = &yes
			if yes {
				opened := took.Seconds()
				rec.Opened = &opened
				rec.Why = ""
			} else {
				rec.Why = why(err)
			}
			rec.At = time.Now().Unix()
			write(s.File, rec)

			n := atomic.AddInt64(&done, 1)
			say(reachEvent{Phase: "testing", Done: int(n), Total: len(answered),
				Login: login, File: s.File, Country: s.Country, Result: &rec}.json())
		}(s)
	}
	wg.Wait()
	SaveReach(copyReach(&mu, reach))

	// -- and, from the server, whether each one carries anything up ----------

	if login && reachVia() != nil && !stopped() {
		carryPass(pool, logins, reach, &mu, width, say, stopped, write)
		SaveReach(copyReach(&mu, reach))
	}

	// Counted rather than left in the per-exit rows. "0 of 37 answered" is
	// true of a line filtering every address and of an account every address
	// turns away, and only one of those is about the exits - so a run says
	// which it found.
	mu.Lock()
	for _, s := range pool {
		rec := reach[s.File]
		if rec.Answered() {
			ok++
		}
		if strings.Contains(rec.Why, REFUSED) {
			refused++
		}
	}
	mu.Unlock()

	return int(done), total, ok, refused, stopped(), nil
}

// carryPass asks each exit that took the account, through the server, to
// carry an upload (carryOne). One that answers and carries less than CarryMin
// is written down as failed, throttled, with what it did carry, so its row
// says why in words. engine.py's _carry_pass.
func carryPass(
	pool []Server, logins Logins, reach map[string]ReachRec, mu *sync.Mutex,
	width int, say func(string), stopped func() bool, write func(string, ReachRec),
) {
	var ready []Server
	mu.Lock()
	for _, s := range pool {
		if reach[s.File].Answered() {
			ready = append(ready, s)
		}
	}
	mu.Unlock()
	if len(ready) == 0 {
		return
	}
	say(reachEvent{Phase: "carrying", Total: len(ready), Login: true}.json())

	gate := newProviderGate(LoginPerProvider)
	wide := make(chan struct{}, width)
	var done int64
	var wg sync.WaitGroup
	for _, s := range ready {
		if stopped() {
			break
		}
		l, have := logins.For(s)
		if !have {
			continue
		}
		wg.Add(1)
		go func(s Server, l Login) {
			defer wg.Done()
			wide <- struct{}{}
			defer func() { <-wide }()
			leave := gate.enter(s)
			defer leave()
			if stopped() {
				return
			}
			rate, err := carryOne(s, l, CarryWait)
			if stopped() {
				return
			}
			mu.Lock()
			rec := reach[s.File]
			mu.Unlock()
			// A throttled exit does not fail, it crawls: past the wait it is
			// 0 KB/s, not an error about the exit.
			var ne net.Error
			if err != nil && (errors.Is(err, context.DeadlineExceeded) ||
				errors.As(err, &ne) && ne.Timeout()) {
				rate, err = 0, nil
			}
			no := false
			if err != nil {
				rec.OK = &no
				rec.Why = why(atServer(err))
			} else {
				up := int(rate) >> 10
				rec.Up = &up
				if rate < CarryMin {
					rec.OK = &no
					rec.Throttled = true
					rec.Why = fmt.Sprintf("throttled at your server: answers, carried %d KB/s up", up)
				} else {
					rec.Throttled = false
				}
			}
			rec.At = time.Now().Unix()
			write(s.File, rec)
			n := atomic.AddInt64(&done, 1)
			say(reachEvent{Phase: "carrying", Done: int(n), Total: len(ready), Login: true,
				File: s.File, Country: s.Country, Result: &rec}.json())
		}(s, l)
	}
	wg.Wait()
}

// aliveFirst is the exits worth signing in to: those that answer a handshake.
//
// One found alive within AliveFor already - by Testing servers or by an
// earlier run - is believed. The rest get the handshake now, which signs in to
// nothing, and the ones that fail it are marked so and go no further.
func aliveFirst(
	answered []Server, before map[string]ReachRec, reach map[string]ReachRec,
	mu *sync.Mutex, timeout time.Duration, width int,
	say func(string), stopped func() bool, write func(string, ReachRec),
) []Server {
	now := time.Now().Unix()
	var alive, need []Server
	for _, s := range answered {
		r := before[s.File]
		if r.Answered() && now-r.At < int64(AliveFor/time.Second) {
			alive = append(alive, s)
		} else {
			need = append(need, s)
		}
	}
	if len(need) == 0 || stopped() {
		if stopped() {
			return alive
		}
		return alive
	}

	var mine sync.Mutex
	var done int64
	gate := newProviderGate(handshakePerProvider)
	wide := make(chan struct{}, width)
	var wg sync.WaitGroup
	for _, s := range need {
		if stopped() {
			break
		}
		wg.Add(1)
		go func(s Server) {
			defer wg.Done()
			wide <- struct{}{}
			defer func() { <-wide }()
			leave := gate.enter(s)
			defer leave()
			if stopped() {
				return
			}
			mu.Lock()
			rec := reach[s.File]
			mu.Unlock()
			took, err := tlsCheck(s, timeout)
			if err == nil {
				opened := took.Seconds()
				rec.Opened = &opened
				rec.Check = CheckTLS
				mine.Lock()
				alive = append(alive, s)
				mine.Unlock()
			} else {
				no := false
				rec.OK = &no
				rec.Why = why(err)
			}
			rec.At = time.Now().Unix()
			write(s.File, rec)
			n := atomic.AddInt64(&done, 1)
			say(reachEvent{Phase: "checking", Done: int(n), Total: len(need),
				File: s.File, Country: s.Country, Result: &rec}.json())
		}(s)
	}
	wg.Wait()
	SaveReach(copyReach(mu, reach))
	return alive
}

// secondLook asks the ones that did not answer again, bounded as above.
func secondLook(
	missed []Server, reach map[string]ReachRec, timeout time.Duration,
	say func(string), stopped func() bool, write func(string, ReachRec), total int,
) (back []Server) {
	wait := min(timeout, secondLookWait)
	deadline := time.Now().Add(secondLookBudget)
	var mu sync.Mutex
	left := int64(len(missed))
	gate := make(chan struct{}, secondLookWidth)
	var wg sync.WaitGroup
	for _, s := range missed {
		if stopped() {
			break
		}
		wg.Add(1)
		go func(s Server) {
			defer wg.Done()
			gate <- struct{}{}
			defer func() { <-gate }()
			if stopped() || time.Now().After(deadline) {
				atomic.AddInt64(&left, -1)
				return
			}
			began := time.Now()
			err := ping1(s.Addr, wait)
			remaining := int(atomic.AddInt64(&left, -1))
			if err != nil {
				say(reachEvent{Phase: "pinging", Done: total, Total: total,
					Again: remaining}.json())
				return // it stands as the first pass left it
			}
			took := int(time.Since(began).Milliseconds())
			rec := ReachRec{Ms: &took, IP: s.Addr, At: time.Now().Unix()}
			write(s.File, rec)
			mu.Lock()
			back = append(back, s)
			mu.Unlock()
			say(reachEvent{Phase: "pinging", Done: total, Total: total,
				Again: remaining, File: s.File, Country: s.Country, Result: &rec}.json())
		}(s)
	}
	wg.Wait()
	return back
}

// ping is one pass of "does the address answer", which is a plain TCP
// connection and nothing else.
//
// This is the number that belongs beside a location, and it was not the
// number being shown before: what was shown was a whole handshake, a
// certificate verified by hand and a CONNECT, which on this line came to
// 1.2-2.6 seconds - a true measurement of something nobody asked about. A
// single round trip to Europe from here is nearer 60ms.
func ping(
	pool []Server, reach map[string]ReachRec, timeout time.Duration, width int,
	say func(string), stopped func() bool, write func(string, ReachRec),
	total, from int,
) (answered, missed []Server) {

	var mu sync.Mutex
	var done int64
	gate := make(chan struct{}, width)
	var wg sync.WaitGroup

	for _, s := range pool {
		if stopped() {
			break
		}
		wg.Add(1)
		go func(s Server) {
			defer wg.Done()
			gate <- struct{}{}
			defer func() { <-gate }()
			if stopped() {
				return
			}

			began := time.Now()
			err := ping1(s.Addr, timeout)
			var rec ReachRec
			if err == nil {
				took := int(time.Since(began).Milliseconds())
				rec = ReachRec{Ms: &took, IP: s.Addr, At: time.Now().Unix()}
				mu.Lock()
				answered = append(answered, s)
				mu.Unlock()
			} else {
				// No answer at the address at all: there is nothing to ask a
				// second question of, so it does not go through the slow pass
				// and does not wait out a TLS timeout that was never going to
				// complete.
				no := false
				rec = ReachRec{OK: &no, Why: why(err), At: time.Now().Unix()}
				if !stopped() {
					mu.Lock()
					missed = append(missed, s)
					mu.Unlock()
				}
			}
			write(s.File, rec)

			n := int(atomic.AddInt64(&done, 1))
			at := n
			if from > 0 {
				at = from
			}
			say(reachEvent{Phase: "pinging", Done: at, Total: total,
				File: s.File, Country: s.Country, Result: &rec}.json())
		}(s)
	}
	wg.Wait()
	return answered, missed
}

// why is the reason, short enough to sit in a row.
func why(err error) string {
	if err == nil {
		return ""
	}
	text := strings.TrimSpace(err.Error())
	if text == "" {
		return "no answer"
	}
	r := []rune(text)
	if len(r) > 60 {
		return string(r[:60])
	}
	return text
}

func copyReach(mu *sync.Mutex, reach map[string]ReachRec) map[string]ReachRec {
	mu.Lock()
	defer mu.Unlock()
	out := make(map[string]ReachRec, len(reach))
	for k, v := range reach {
		out[k] = v
	}
	return out
}
