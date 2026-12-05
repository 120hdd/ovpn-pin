package core

import "testing"

func TestCountryPlace(t *testing.T) {
	fr, ok := CountryPlace("fr")
	if !ok || fr.Zone != "Europe/Paris" || fr.Lat < 48 || fr.Lat > 49 || fr.City != "Paris" {
		t.Fatalf("fr: %+v %v", fr, ok)
	}
	if uk, ok := CountryPlace("gb"); !ok || uk.Zone != "Europe/London" || uk.Country != "uk" {
		t.Fatalf("gb is the app's uk: %+v %v", uk, ok)
	}
	if au, _ := CountryPlace("AU"); au.Zone != "Australia/Sydney" {
		t.Fatalf("au: %+v", au)
	}
	if _, ok := CountryPlace("zz"); ok {
		t.Fatal("zz placed")
	}
}

func TestParsePlace(t *testing.T) {
	p, err := parsePlace([]byte(`{"success":true,"latitude":48.85,"longitude":2.35,"city":"Paris",` +
		`"country_code":"FR","timezone":{"id":"Europe/Paris"}}`))
	if err != nil || p.City != "Paris" || p.Country != "fr" || p.From != "lookup" {
		t.Fatalf("%+v %v", p, err)
	}
	if _, err := parsePlace([]byte(`{"success":false}`)); err == nil {
		t.Fatal("a refusal taken as a place")
	}
}

func TestPlaceForFallsBackToTheCountry(t *testing.T) {
	p, ok := PlaceFor(nil, "de", 0)
	if !ok || p.Zone != "Europe/Berlin" || p.From != "country" {
		t.Fatalf("%+v %v", p, ok)
	}
}

func TestSplitGuard(t *testing.T) {
	s, err := NewSplit(SplitBypass, false, []string{"5.0.0.0/8"}, nil, "")
	if err != nil {
		t.Fatal(err)
	}
	if s.Guards() {
		t.Fatal("guards before told to")
	}
	s.Guard([]int{10123, -1})
	if !s.Guards() || !s.Guarded(10123) || s.Guarded(10124) || s.Guarded(-1) {
		t.Fatal("guard set wrong")
	}
	var none *Split
	if none.Guards() || none.Guarded(10123) {
		t.Fatal("nil split guards")
	}
}

func TestSplitGuardAll(t *testing.T) {
	s, err := NewSplit(SplitBypass, true, nil, nil, "")
	if err != nil {
		t.Fatal(err)
	}
	s.GuardAll()
	// Every app, whoever owns the flow - including one the platform could
	// not name (-1), which is exactly the case no list can cover.
	if !s.GuardsAll() || !s.Guards() || !s.Guarded(10123) || !s.Guarded(-1) {
		t.Fatal("guard-all does not hold every app back")
	}
	var none *Split
	none.GuardAll()
	if none.GuardsAll() {
		t.Fatal("nil split guards all")
	}
}
