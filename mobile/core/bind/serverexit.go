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
//     fastest that carried anything at all. One that carried nothing is
//     written down as throttled at your server, so the list says so too.
//
// Nothing carried at all is an error, not a connection: a tunnel through an
// exit that moves no bytes is "Connected" over nothing.
//
// Each exit is signed in to with its own provider's account - NordVPN's on
// its port 89. Firefox VPN is left out: its pass is a bearer token renewed
// every few minutes, which the server's chain cannot be given.
//
// A pick of one server is that server, measured - and kept when it carries.
// One that answers the server and carries nothing up is replaced by its
// provider's nearest that does, same city first, then same country (the
// desktop's _relay_near): the Result's From names the one picked and Near
// says where the other was found. Nothing nearby carrying either is an error.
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
	hand := strings.HasPrefix(code, "file:")
	if hand || tries < 1 {
		tries = 1
	}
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
	run := serverExitRun{cfg: cfg, apiPassword: apiPassword, login: login,
		timeout: time.Duration(timeoutMs) * time.Millisecond}

	cands, err := run.signable(pool, code)
	if err != nil {
		return nil, err
	}
	r, err := bestFrom(run, relayOrder(cands, core.LoadReach()), tries)
	var thr *throttledErr
	if hand && len(cands) == 1 && errors.As(err, &thr) {
		return c.nearServerExit(run, cands[0])
	}
	return r, err
}

// bestFrom is run.best, as a variable so a test can answer for the server.
var bestFrom = func(run serverExitRun, cands []core.Server, tries int) (*Result, error) {
	return run.best(cands, tries)
}

// serverExitRun is what one connect through the server holds while it picks.
type serverExitRun struct {
	cfg         *ServerConfig
	apiPassword string
	login       func(provider string) (string, string)
	timeout     time.Duration
}

// throttledErr is every exit the server reached carrying nothing up.
type throttledErr struct{ last error }

func (e *throttledErr) Error() string {
	return fmt.Sprintf("no exit your server reached carried an upload through it (%v)", e.last)
}

// signable is the pool less what the server cannot be given: Firefox's
// exits, and any provider without an account here.
func (r serverExitRun) signable(pool []core.Server, code string) ([]core.Server, error) {
	var firefox, unsigned int
	var cands []core.Server
	for _, s := range pool {
		if s.Provider == "firefox" {
			firefox++
			continue
		}
		if u, _ := r.login(s.Provider); u == "" {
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
	return cands, nil
}

func (r serverExitRun) setOn(s core.Server) error {
	user, pass := r.login(s.Provider)
	addr := net.JoinHostPort(s.Addr, strconv.Itoa(core.ProxyPortFor(s.Provider)))
	// s.Name too: a Windscribe exit is dialled from the server by its
	// name, which there is what carries (core exitChainTLS).
	return core.SetExit(r.cfg.Domain, r.cfg.Port, r.apiPassword, r.cfg.Pin, addr, user, pass, s.File, s.Name, 15*time.Second)
}

// best is the steps above over cands, already in order.
func (r serverExitRun) best(cands []core.Server, tries int) (*Result, error) {
	single := *r.cfg
	single.Mode = string(core.ModeSingle)
	way := single.server()
	alive, why := reachedFromServer(cands, way, tries, r.timeout)
	way.Close()
	if len(alive) == 0 {
		return nil, errors.New("your server reaches none of these exits: " + why)
	}

	type tried struct {
		s    core.Server
		rate float64
	}
	var best *tried
	var last error
	carried := map[string]float64{}
	for _, s := range alive {
		if err := r.setOn(s); err != nil {
			return nil, err // the server itself refused: no other exit will fare better
		}
		multi := *r.cfg
		multi.Mode = "multi"
		srv := multi.server()
		rate, err := core.UploadRate(srv, 256<<10, r.timeout)
		srv.Close()
		if err != nil || rate <= 0 {
			if err == nil {
				err = errors.New("nothing went up")
			}
			last = fmt.Errorf("%s: %w", s.Name, err)
			carried[s.File] = 0
			continue
		}
		carried[s.File] = rate
		if best == nil || rate > best.rate {
			best = &tried{s, rate}
		}
		if rate >= goodUpload {
			break
		}
	}
	noteCarried(carried)
	if best == nil {
		return nil, &throttledErr{last}
	}
	// The best was not the last one set: put it back.
	if err := r.setOn(best.s); err != nil {
		return nil, err
	}
	s := best.s
	return &Result{Addr: s.Addr, Name: s.Name, Path: s.Path, File: s.File, Provider: s.Provider,
		TookMs: int(best.rate / 1024)}, nil
}

// noteCarried writes what each exit carried up into the relay's store: one
// that answered the server and carried nothing is throttled there, and its
// row says so rather than staying green.
func noteCarried(carried map[string]float64) {
	if core.VantageName() == "" || len(carried) == 0 {
		return
	}
	reach := core.LoadReach()
	for file, rate := range carried {
		rec := reach[file]
		up := int(rate) >> 10
		rec.Up = &up
		rec.At = time.Now().Unix()
		if rate <= 0 {
			no := false
			rec.OK = &no
			rec.Throttled = true
			rec.Why = "throttled at your server: answers, carried 0 KB/s up"
		} else {
			rec.Throttled = false
		}
		reach[file] = rec
	}
	_ = core.SaveReach(reach)
}

// nearServerExit is a hand-picked exit that carried nothing, replaced by one
// of its provider's that does: the same city first, then the same country.
func (c *Client) nearServerExit(run serverExitRun, picked core.Server) (*Result, error) {
	c.mu.Lock()
	cat := c.cat
	c.mu.Unlock()
	if cat == nil {
		return nil, errors.New("no servers loaded")
	}
	var city, country []core.Server
	for _, s := range cat.Servers() {
		if s.File == picked.File || s.Provider != picked.Provider || s.Country != picked.Country {
			continue
		}
		if picked.City != "" && s.City == picked.City {
			city = append(city, s)
		} else {
			country = append(country, s)
		}
	}
	from := picked.Name + " (" + picked.Addr + ")"
	for _, tier := range []struct {
		pool []core.Server
		near string
	}{{city, "in the same city"}, {country, "in the same country"}} {
		cands, err := run.signable(tier.pool, picked.Country)
		if err != nil || len(cands) == 0 {
			continue
		}
		r, err := bestFrom(run, relayOrder(cands, core.LoadReach()), 6)
		if err != nil {
			continue
		}
		r.From, r.Near = from, tier.near
		return r, nil
	}
	return nil, errors.New("that server answers your server but carries almost nothing from " +
		"there, and no other one nearby carried an upload either. Pick another location, " +
		"or connect without your server")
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
