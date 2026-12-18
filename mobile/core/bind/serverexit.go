package relay

import (
	"errors"
	"fmt"
	"net"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// ExitFor is the provider exit server + exit leaves by, for a pick: a
// country, a city, one server, or "auto". The first of the pick's pool, as
// the desktop's address_for has it - nothing is asked from the phone, because
// whether an exit answers this line says nothing about whether it answers
// the server, which is the one that dials it.
//
// Load has to have run first; the pool comes from the catalogue it builds.
func (c *Client) ExitFor(code string) (*Result, error) {
	pool, err := c.exitPool(code)
	if err != nil {
		return nil, err
	}
	s := pool[0]
	return &Result{Addr: s.Addr, Name: s.Name, Path: s.Path, File: s.File, Provider: s.Provider}, nil
}

func (c *Client) exitPool(code string) ([]core.Server, error) {
	c.mu.Lock()
	cat := c.cat
	c.mu.Unlock()
	if cat == nil {
		return nil, errors.New("no servers loaded")
	}
	if code == "auto" {
		code = ""
	}
	pool := cat.Pool(code)
	if len(pool) == 0 {
		return nil, errors.New("no exit in " + code)
	}
	return pool, nil
}

// Upload worth keeping, in bytes a second. A throttled exit carries 10-20
// KB/s up from an Iranian server; a free one carries whatever the phone's own
// line does, which is hundreds.
const goodUpload = 64 << 10

// BestServerExit points the server at the pick's exit that uploads, and says
// which it was. The desktop's Api._relay_by_chain.
//
// From a server in Iran, upload is throttled per foreign exit IP, so the
// first exit of a city is as likely as not to carry nothing up. So:
//
//   - The pick's exits in the order the relay's own tests left them
//     (SetRelayVantage): answered the server, fastest first; never asked
//     from there; refused by it.
//   - A handshake from the server, a dozen at a time, until `tries` answer:
//     an exit the server cannot reach is never set, and what each said goes
//     into the relay's store, so the list shows what connecting found.
//   - Each of those set on the server in turn and asked to carry a 256 KB
//     upload end to end - the phone's line, the server, the exit - and the
//     first that does it at a usable rate is kept. None good enough: the
//     fastest that carried anything at all.
//
// Nothing carried at all is an error, not a connection: a tunnel through an
// exit that moves no bytes is "Connected" over nothing.
//
// Each exit is signed in to with its own provider's account - NordVPN's on
// its port 89. Firefox VPN is left out: its pass is a bearer token renewed
// every few minutes, which the server's chain cannot be given.
//
// A pick of one server is that server, measured but not replaced: it was
// chosen by hand.
//
// The Result's TookMs is the measured upload, in KB/s.
func (c *Client) BestServerExit(cfg *ServerConfig, apiPassword, code, ssUser, ssPassword,
	wsUser, wsPassword, nordUser, nordPassword string, tries, timeoutMs int) (*Result, error) {

	if cfg == nil || cfg.Domain == "" {
		return nil, errors.New("no server configured")
	}
	pool, err := c.exitPool(code)
	if err != nil {
		return nil, err
	}
	if strings.HasPrefix(code, "file:") || tries < 1 {
		tries = 1
	}
	timeout := time.Duration(timeoutMs) * time.Millisecond

	login := func(provider string) (string, string) {
		switch provider {
		case "windscribe":
			return wsUser, wsPassword
		case "nordvpn":
			return nordUser, nordPassword
		case "firefox":
			return "", ""
		}
		return ssUser, ssPassword
	}
	var firefox, unsigned int
	var cands []core.Server
	for _, s := range pool {
		if s.Provider == "firefox" {
			firefox++
			continue
		}
		if u, _ := login(s.Provider); u == "" {
			unsigned++
			continue
		}
		cands = append(cands, s)
	}
	if len(cands) == 0 {
		if firefox > 0 && unsigned == 0 {
			return nil, errors.New("Firefox VPN can't be your server's exit - its pass is renewed " +
				"every few minutes, and the server has to hold a password. Pick a location " +
				"another provider has")
		}
		return nil, errors.New("no account for any exit in " + code)
	}
	cands = relayOrder(cands, core.LoadReach())

	single := *cfg
	single.Mode = string(core.ModeSingle)
	way := single.server()
	alive, why := reachedFromServer(cands, way, tries, timeout)
	way.Close()
	if len(alive) == 0 {
		return nil, errors.New("your server reaches none of these exits: " + why)
	}

	type tried struct {
		s    core.Server
		user string
		pass string
		rate float64
	}
	setOn := func(s core.Server, user, pass string) error {
		addr := net.JoinHostPort(s.Addr, strconv.Itoa(core.ProxyPortFor(s.Provider)))
		// s.Name too: a Windscribe exit is dialled from the server by its
		// name, which there is what carries (core exitChainTLS).
		return core.SetExit(cfg.Domain, cfg.Port, apiPassword, cfg.Pin, addr, user, pass, s.File, s.Name, 15*time.Second)
	}
	var best *tried
	var last error
	for _, s := range alive {
		user, pass := login(s.Provider)
		if err := setOn(s, user, pass); err != nil {
			return nil, err // the server itself refused: no other exit will fare better
		}
		multi := *cfg
		multi.Mode = "multi"
		srv := multi.server()
		rate, err := core.UploadRate(srv, 256<<10, timeout)
		srv.Close()
		if err != nil || rate <= 0 {
			if err == nil {
				err = errors.New("nothing went up")
			}
			last = fmt.Errorf("%s: %w", s.Name, err)
			continue
		}
		if best == nil || rate > best.rate {
			best = &tried{s, user, pass, rate}
		}
		if rate >= goodUpload {
			break
		}
	}
	if best == nil {
		return nil, fmt.Errorf("no exit your server reached carried an upload through it (%v)", last)
	}
	// The best was not the last one set: put it back.
	if err := setOn(best.s, best.user, best.pass); err != nil {
		return nil, err
	}
	s := best.s
	return &Result{Addr: s.Addr, Name: s.Name, Path: s.Path, File: s.File, Provider: s.Provider,
		TookMs: int(best.rate / 1024)}, nil
}

// relayOrder is the desktop's _relay_order: answered the server, fastest
// first; never asked from there; refused by it. Stable, so the catalogue's
// order stands within each.
func relayOrder(pool []core.Server, reach map[string]core.ReachRec) []core.Server {
	rank := func(s core.Server) (int, float64) {
		r, ok := reach[s.File]
		switch {
		case !ok || r.OK == nil:
			return 1, 0
		case *r.OK:
			if r.Ms != nil {
				return 0, float64(*r.Ms)
			}
			if r.Opened != nil {
				return 0, *r.Opened * 1000
			}
			return 0, 0
		}
		return 2, 0
	}
	out := append([]core.Server(nil), pool...)
	sort.SliceStable(out, func(i, j int) bool {
		ri, mi := rank(out[i])
		rj, mj := rank(out[j])
		if ri != rj {
			return ri < rj
		}
		return mi < mj
	})
	return out
}

// How many exits a connect asks the server to shake hands with at once, and
// how long each is given.
const (
	relayCheckWidth = 12
	relayCheckWait  = 6 * time.Second
)

// reachedFromServer is the first `want` of pool, in order, that complete a
// TLS handshake when the server dials them - a dozen at a time - and why the
// last one that did not, did not. What each said goes into the reach store
// of the vantage (the relay's), so the list shows what connecting found.
func reachedFromServer(pool []core.Server, way core.Way, want int, timeout time.Duration) ([]core.Server, string) {
	wait := relayCheckWait
	if timeout > wait {
		wait = timeout
	}
	reach := core.LoadReach()
	var alive []core.Server
	why := "no answer"
	for at := 0; at < len(pool) && len(alive) < want; at += relayCheckWidth {
		batch := pool[at:min(at+relayCheckWidth, len(pool))]
		took := make([]time.Duration, len(batch))
		errs := make([]error, len(batch))
		var wg sync.WaitGroup
		for i, s := range batch {
			wg.Add(1)
			go func(i int, s core.Server) {
				defer wg.Done()
				took[i], errs[i] = core.TLSCheckThrough(s, wait, way)
			}(i, s)
		}
		wg.Wait()
		for i, s := range batch {
			rec := reach[s.File]
			ok := errs[i] == nil
			rec.OK = &ok
			rec.At = time.Now().Unix()
			if ok {
				opened := took[i].Seconds()
				rec.Opened = &opened
				rec.Check = core.CheckTLS
				rec.Why = ""
				if len(alive) < want {
					alive = append(alive, s)
				}
			} else {
				rec.Why = errs[i].Error()
				why = s.Name + ": " + rec.Why
			}
			reach[s.File] = rec
		}
	}
	if core.VantageName() != "" {
		_ = core.SaveReach(reach)
	}
	return alive, why
}
