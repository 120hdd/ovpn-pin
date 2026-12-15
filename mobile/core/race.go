package core

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// RaceWidth is how many exits are asked at once.
//
// Eight rather than something impressive. Measured on the line this repo was
// written on, racing wider makes it slower, because the handshakes compete
// for the same upstream:
//
//	width  6   0.86s  1.02s  1.14s
//	width 10   1.11s  1.16s  1.02s
//	width 16   1.39s  1.38s  1.36s
//	width 24   1.89s  2.25s  2.14s
//
// Eight also stages itself: the pool keeps feeding candidates in, so a bad
// moment when only one exit in twenty is accepting still works through the
// list, just over a few more rounds.
const RaceWidth = 8

// Progress is what the window is told while it waits. Called from whichever
// goroutine finished a probe, so an implementation that touches UI has to
// hand the work on itself.
type Progress func(asked, total int)

// Winner is the exit that answered first, and how long it took to say so.
type Winner struct {
	Server Server
	Took   time.Duration
}

var (
	// ErrNoServers is nothing to race, which is a different thing from
	// racing and having them all refuse - one is a missing folder or a
	// filter that matched nothing, the other is the line or the account.
	ErrNoServers  = errors.New("no-servers")
	ErrAllRefused = errors.New("all-refused")
)

// RefusedError is a race lost to the account rather than to the line: most
// of the exits asked answered 407, "no proxy for this account". The same
// verdict engine.py reaches - at least three, and more than half of those
// asked, because a run also collects timeouts and a handful of them should
// not turn a clear answer back into a vague one.
//
// Its text names the providers, which is how the phone learns whose account
// to swap for the next one: "credentials-refused: 5 of 6 Windscribe exits
// turned this account away".
type RefusedError struct {
	Refused, Asked int
	By             map[string]int
}

func (e *RefusedError) Error() string {
	names := make([]string, 0, len(e.By))
	for p := range e.By {
		names = append(names, providerTitle(p))
	}
	sort.Strings(names)
	return fmt.Sprintf("credentials-refused: %d of %d %s exits turned this account away",
		e.Refused, e.Asked, strings.Join(names, " and "))
}

// Providers is who refused, most refusals first.
func (e *RefusedError) Providers() []string {
	out := make([]string, 0, len(e.By))
	for p := range e.By {
		out = append(out, p)
	}
	sort.Slice(out, func(i, j int) bool {
		if e.By[out[i]] != e.By[out[j]] {
			return e.By[out[i]] > e.By[out[j]]
		}
		return out[i] < out[j]
	})
	return out
}

func providerTitle(p string) string {
	switch p {
	case "windscribe":
		return "Windscribe"
	case "nordvpn":
		return "NordVPN"
	case "firefox":
		return "Firefox VPN"
	case "", "surfshark":
		return "Surfshark"
	}
	return p
}

// refusedVerdict is the tally turned into an answer, or nil when it is not
// one about the account.
func refusedVerdict(asked int, by map[string]int) error {
	refused := 0
	for _, n := range by {
		refused += n
	}
	if refused >= 3 && refused*2 > asked {
		return &RefusedError{Refused: refused, Asked: asked, By: by}
	}
	return nil
}

// askExit is AskExit, held where a test can stand in for the network.
var askExit = AskExit

// Race asks the candidates and takes the first that says yes.
//
// First rather than best. An earlier version of the desktop waited for two so
// it could pick the quicker, and paid the difference between them on every
// connect - which is not worth a second of somebody's time.
//
// The context is the cancel: a caller that gives up releases Race
// immediately, rather than at the timeout of the slowest probe still in
// flight. The probes it leaves behind are goroutines holding one socket each
// and they end on their own deadline, which is what the desktop's
// shutdown(wait=False) amounts to.
func Race(ctx context.Context, servers []Server, logins Logins,
	timeout time.Duration, width int, progress Progress) (Winner, error) {

	if len(servers) == 0 {
		return Winner{}, ErrNoServers
	}
	// Before the race rather than inside it, so "you are not signed in to
	// that" is an answer that arrives at once instead of after eighty
	// timeouts - and so a folder holding both providers still races the half
	// there is a credential for.
	servers, err := logins.Keep(servers)
	if err != nil {
		return Winner{}, err
	}
	if width <= 0 {
		width = RaceWidth
	}

	ctx, stop := context.WithCancel(ctx)
	defer stop()

	total := len(servers)
	var done int64
	if progress != nil {
		progress(0, total)
	}

	// Buffered by the width, so the goroutines that lose the race can post
	// their result and exit rather than blocking forever on a channel nobody
	// will read again.
	found := make(chan Winner, width)
	feed := make(chan Server)

	// Who said 407, per provider: the difference between "the line" and "the
	// account", which an all-refused alone cannot tell apart.
	var tally sync.Mutex
	refusedBy := map[string]int{}

	var wg sync.WaitGroup
	for i := 0; i < width; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for s := range feed {
				if ctx.Err() != nil {
					return
				}
				login, ok := logins.For(s)
				if !ok {
					continue
				}
				took, err := askExit(s, login, timeout)

				n := atomic.AddInt64(&done, 1)
				// Every fourth, and the last. One call per probe would be
				// eight redraws a second for the whole run.
				if progress != nil && (n%4 == 0 || int(n) == total) {
					progress(int(n), total)
				}
				if err != nil {
					if strings.Contains(err.Error(), REFUSED) {
						p := s.Provider
						if p == "" {
							p = "surfshark"
						}
						tally.Lock()
						refusedBy[p]++
						tally.Unlock()
					}
					continue
				}
				select {
				case found <- Winner{Server: s, Took: took}:
				default:
				}
				return
			}
		}()
	}

	go func() {
		defer close(feed)
		for _, s := range servers {
			select {
			case feed <- s:
			case <-ctx.Done():
				return
			}
		}
	}()

	// Closed once every worker has stopped, which is how "they all refused"
	// is told apart from "still going".
	exhausted := make(chan struct{})
	go func() {
		wg.Wait()
		close(exhausted)
	}()

	select {
	case w := <-found:
		return w, nil
	case <-exhausted:
		// One last look: a winner posted in the same moment the last worker
		// finished would otherwise be dropped on the floor.
		select {
		case w := <-found:
			return w, nil
		default:
			tally.Lock()
			verdict := refusedVerdict(int(atomic.LoadInt64(&done)), refusedBy)
			tally.Unlock()
			if verdict != nil {
				return Winner{}, verdict
			}
			return Winner{}, ErrAllRefused
		}
	case <-ctx.Done():
		return Winner{}, ctx.Err()
	}
}
