package relay

import (
	"sync"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// The vantage the exits are judged from, across the bridge: core/vantage.go.
var relayWay struct {
	mu  sync.Mutex
	way core.ServerWay
	cfg *ServerConfig
}

// SetRelayVantage judges the exits from the user's server - the way the
// phone connects with server + exit - or, with nil, from this line again.
//
// Testing servers and a country's real ping then dial every exit through the
// server's port that leaves there, and their records go to the server's own
// store, which the list reads after the next ScanFolder. A run in flight is
// stopped: its answers would land in the store of the other vantage.
func SetRelayVantage(cfg *ServerConfig) {
	stopReach()
	relayWay.mu.Lock()
	defer relayWay.mu.Unlock()
	if relayWay.way != nil {
		relayWay.way.Close()
		relayWay.way = nil
	}
	relayWay.cfg = nil
	if cfg == nil || cfg.Domain == "" {
		core.SetVantage("", nil)
		return
	}
	single := *cfg
	single.Mode = string(core.ModeSingle)
	relayWay.way = single.server()
	relayWay.cfg = &single
	core.SetVantage("relay-"+cfg.Domain, relayWay.way)
}

// RelayVantage is the server's host when the exits are judged from there.
func RelayVantage() string {
	relayWay.mu.Lock()
	defer relayWay.mu.Unlock()
	if relayWay.cfg == nil {
		return ""
	}
	return relayWay.cfg.Domain
}

// relayVantage is the server's single-mode config and way, or nils.
func relayVantage() (*ServerConfig, core.ServerWay) {
	relayWay.mu.Lock()
	defer relayWay.mu.Unlock()
	return relayWay.cfg, relayWay.way
}

func stopReach() {
	reachMu.Lock()
	defer reachMu.Unlock()
	if reachStop != nil {
		close(reachStop)
		reachStop = nil
	}
}
