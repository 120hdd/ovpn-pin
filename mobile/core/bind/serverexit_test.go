package relay

import (
	"testing"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// Answered the server, fastest first; never asked from there; refused by it.
func TestRelayOrderPutsWhatTheServerReachedFirst(t *testing.T) {
	yes, no := true, false
	slow, fast := 300, 40
	pool := []core.Server{{File: "dead"}, {File: "unasked"}, {File: "slow"}, {File: "fast"}}
	reach := map[string]core.ReachRec{
		"dead": {OK: &no},
		"slow": {OK: &yes, Ms: &slow},
		"fast": {OK: &yes, Ms: &fast},
	}
	got := relayOrder(pool, reach)
	want := []string{"fast", "slow", "unasked", "dead"}
	for i, s := range got {
		if s.File != want[i] {
			t.Fatalf("order %v, want %v", files(got), want)
		}
	}
}

func files(p []core.Server) (out []string) {
	for _, s := range p {
		out = append(out, s.File)
	}
	return
}
