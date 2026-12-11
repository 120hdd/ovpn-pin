package core

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"
)

// Where the exit is, for geo spoofing: the phone reports the exit's position
// to apps while connected, so a browser's location agrees with its address.
//
// Asked of a geolocation service through the exit itself, so the answer is
// about the address sites actually see and comes with its city. When that
// does not answer, the country the window already confirmed is placed at its
// main time zone's city - lists/country-geo.txt, made by lists/geo.py from
// the tz database, the same table the desktop falls back on.

//go:embed lists/country-geo.txt
var countryGeo string

// Place is a position and the zone that goes with it.
type Place struct {
	Lat     float64 `json:"lat"`
	Lon     float64 `json:"lon"`
	Zone    string  `json:"zone"`
	City    string  `json:"city"`
	Country string  `json:"country"`
	// "lookup" when the service said, "country" when it is the table's.
	From string `json:"from"`
}

const placeService = "https://ipwho.is/"

// CountryPlace is a country's main zone and that zone's city.
func CountryPlace(cc string) (Place, bool) {
	cc = Canon(strings.ToLower(strings.TrimSpace(cc)))
	for _, line := range listLines(countryGeo) {
		f := strings.Fields(line)
		if len(f) < 4 || f[0] != cc {
			continue
		}
		lat, err1 := strconv.ParseFloat(f[2], 64)
		lon, err2 := strconv.ParseFloat(f[3], 64)
		if err1 != nil || err2 != nil {
			return Place{}, false
		}
		city := f[1][strings.LastIndexByte(f[1], '/')+1:]
		return Place{Lat: lat, Lon: lon, Zone: f[1],
			City: strings.ReplaceAll(city, "_", " "), Country: cc, From: "country"}, true
	}
	return Place{}, false
}

// PlaceThrough asks the geolocation service where the exit is, through it.
func PlaceThrough(ctx context.Context, w Way, timeout time.Duration) (Place, error) {
	if w == nil {
		return Place{}, errors.New("no way out to ask through")
	}
	client := &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			Proxy: nil,
			// By name, and the exit resolves it: through the exit is the
			// point, and the phone's own resolver is the one that forges.
			DialContext: func(_ context.Context, _, addr string) (net.Conn, error) {
				conn, spare, err := w.Open(addr, timeout)
				if err != nil {
					return nil, err
				}
				if len(spare) > 0 {
					conn.Close()
					return nil, errors.New("the exit spoke before it was asked to")
				}
				return conn, nil
			},
			TLSHandshakeTimeout: timeout,
			DisableKeepAlives:   true,
		},
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, placeService, nil)
	if err != nil {
		return Place{}, err
	}
	resp, err := client.Do(req)
	if err != nil {
		return Place{}, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 65536))
	if err != nil {
		return Place{}, err
	}
	return parsePlace(body)
}

func parsePlace(body []byte) (Place, error) {
	var got struct {
		Success     bool    `json:"success"`
		Lat         float64 `json:"latitude"`
		Lon         float64 `json:"longitude"`
		City        string  `json:"city"`
		CountryCode string  `json:"country_code"`
		Timezone    struct {
			ID string `json:"id"`
		} `json:"timezone"`
	}
	if err := json.Unmarshal(body, &got); err != nil {
		return Place{}, err
	}
	if !got.Success || (got.Lat == 0 && got.Lon == 0) {
		return Place{}, errors.New("the geolocation service did not place the exit")
	}
	return Place{Lat: got.Lat, Lon: got.Lon, Zone: got.Timezone.ID, City: got.City,
		Country: Canon(strings.ToLower(got.CountryCode)), From: "lookup"}, nil
}

// PlaceFor is where the exit is: asked through it, or failing that, the
// country's place. ok is false only when neither says anything.
func PlaceFor(w Way, country string, timeout time.Duration) (Place, bool) {
	if w != nil {
		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		p, err := PlaceThrough(ctx, w, timeout)
		cancel()
		// A lookup that disagrees with the confirmed country is the
		// service's mistake about this address, not a move.
		if err == nil && (country == "" || p.Country == "" || p.Country == Canon(country)) {
			return p, true
		}
	}
	return CountryPlace(country)
}
