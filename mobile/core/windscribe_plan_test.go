package core

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const gb = int64(1) << 30

func TestPlanOfReadsTheSessionAnswer(t *testing.T) {
	p := planOf(map[string]any{
		"is_premium": float64(0), "status": float64(1),
		"traffic_used": float64(3.2 * float64(gb)), "traffic_max": float64(10 * gb),
		"last_reset": "2026-11-20",
	})
	if p.Premium || p.Status != StatusOK {
		t.Fatalf("free, in good standing: %+v", p)
	}
	if got := p.Usage(); got != "Free · 3.2 of 10 GB used" {
		t.Fatalf("usage %q", got)
	}
	if p.Limit() != "" {
		t.Fatalf("no limit in good standing: %q", p.Limit())
	}
}

func TestUsedUpMonthSaysSoWithTheResetDay(t *testing.T) {
	p := Plan{Status: StatusOut, Used: 10 * gb, Max: 10 * gb, Reset: "2026-11-20"}
	said := p.Limit()
	for _, want := range []string{"used up its free data", "10 of 10 GB", "20 Dec 2026"} {
		if !strings.Contains(said, want) {
			t.Fatalf("%q missing %q", said, want)
		}
	}
	if p.LimitUntil() != p.ResetDay().Unix() {
		t.Fatalf("a used-up month holds until the reset")
	}
}

func TestProAndBanned(t *testing.T) {
	pro := Plan{Premium: true, Status: StatusOut, Max: -1, Expires: "2026-11-30"}
	if pro.Usage() != "Pro" || !strings.Contains(pro.Limit(), "Pro plan has run out") {
		t.Fatalf("pro: %q %q", pro.Usage(), pro.Limit())
	}
	if pro.LimitUntil() != 0 {
		t.Fatalf("a run-out plan lasts until somebody acts")
	}
	if !strings.Contains(Plan{Status: StatusBanned}.Limit(), "disabled") {
		t.Fatalf("banned")
	}
}

func TestResetDayAtTheEndOfAMonth(t *testing.T) {
	if got := (Plan{Reset: "2026-01-31"}).ResetDay().Format("2006-01-02"); got != "2026-02-28" {
		t.Fatalf("31 Jan resets on %s", got)
	}
	if got := (Plan{Reset: "2026-12-15"}).ResetDay().Format("2006-01-02"); got != "2027-01-15" {
		t.Fatalf("15 Dec resets on %s", got)
	}
	if !(Plan{}).ResetDay().IsZero() {
		t.Fatalf("no date, no day")
	}
}

func TestPruneTakesOnlyTheOtherListsWindscribeExits(t *testing.T) {
	dir := t.TempDir()
	stale := "de-fra.ws.de-042.totallyacdn.com_135.136.0.2.ovpn"
	kept := "de-fra.ws.de-040.totallyacdn.com_146.70.62.66.ovpn"
	theirs := "de-fra.prod.surfshark.com_1.2.3.4.ovpn"
	for _, n := range []string{stale, kept, theirs} {
		if err := os.WriteFile(filepath.Join(dir, n), nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	keep := map[string]WsNote{ConfigStem(kept): {}}
	if gone := pruneWindscribe(keep, dir); gone != 1 {
		t.Fatalf("pruned %d", gone)
	}
	for n, want := range map[string]bool{stale: false, kept: true, theirs: true} {
		_, err := os.Stat(filepath.Join(dir, n))
		if (err == nil) != want {
			t.Fatalf("%s present=%v", n, err == nil)
		}
	}
}

func TestFleetTierIsProUntilToldOtherwise(t *testing.T) {
	SetDataDir(t.TempDir())
	if FleetTier() != TierPro {
		t.Fatalf("nothing recorded is the Pro list, as every fetch used to be")
	}
	if err := writeJSON(windscribeFleetPath(), map[string]any{"tier": TierFree}); err != nil {
		t.Fatal(err)
	}
	if FleetTier() != TierFree {
		t.Fatalf("free recorded")
	}
}
