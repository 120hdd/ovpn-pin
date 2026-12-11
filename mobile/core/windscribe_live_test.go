package core

import (
	"context"
	"os"
	"testing"
	"time"
)

// Asks the real Windscribe for both lists. Off unless RELAY_LIVE=1: it is
// the network, and the network on this line is not a fact to build on.
func TestLiveFreeAndProListsShareNoHost(t *testing.T) {
	if os.Getenv("RELAY_LIVE") != "1" {
		t.Skip("set RELAY_LIVE=1 to ask Windscribe")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	free, err := WindscribeServers(ctx, 40*time.Second, false)
	if err != nil {
		t.Fatal(err)
	}
	pro, err := WindscribeServers(ctx, 40*time.Second, true)
	if err != nil {
		t.Fatal(err)
	}
	seen := map[string]bool{}
	for _, s := range pro {
		seen[s.Hostname] = true
	}
	for _, s := range free {
		if seen[s.Hostname] {
			t.Fatalf("%s is on both lists", s.Hostname)
		}
		if s.Premium {
			t.Fatalf("%s marked premium on the free list", s.Hostname)
		}
	}
	if len(free) < 10 || len(pro) < 100 {
		t.Fatalf("free %d, pro %d", len(free), len(pro))
	}
	t.Logf("free %d hosts, pro %d hosts, none shared", len(free), len(pro))
}
