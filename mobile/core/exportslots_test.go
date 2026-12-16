package core

import (
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeGost is the server's API, in memory: chains and services by name, a
// PUT of one it lacks answered as gost answers it (a 400 "not found" - see
// putOrPost), and whether the running config was saved.
type fakeGost struct {
	mu       sync.Mutex
	chains   map[string]map[string]any
	services map[string]map[string]any
	saved    int
	noSave   bool
}

func newFakeGost(t *testing.T) (*fakeGost, string, int) {
	t.Helper()
	g := &fakeGost{chains: map[string]map[string]any{}, services: map[string]map[string]any{}}
	srv := httptest.NewTLSServer(http.HandlerFunc(g.serve))
	t.Cleanup(srv.Close)
	host, port, _ := net.SplitHostPort(strings.TrimPrefix(srv.URL, "https://"))
	p, _ := strconv.Atoi(port)
	return g, host, p
}

func (g *fakeGost) serve(w http.ResponseWriter, r *http.Request) {
	g.mu.Lock()
	defer g.mu.Unlock()
	path := strings.TrimPrefix(r.URL.Path, "/api/")
	var body map[string]any
	if b, _ := io.ReadAll(r.Body); len(b) > 0 {
		json.Unmarshal(b, &body)
	}
	kind, name, _ := strings.Cut(strings.TrimPrefix(path, "config/"), "/")
	store := map[string]map[string]map[string]any{"chains": g.chains, "services": g.services}[kind]
	switch {
	case r.Method == http.MethodPost && path == "config":
		if g.noSave {
			w.WriteHeader(500)
			return
		}
		g.saved++
	case r.Method == http.MethodGet && path == "config/chains":
		list := []any{}
		for _, c := range g.chains {
			list = append(list, c)
		}
		json.NewEncoder(w).Encode(map[string]any{"data": map[string]any{"list": list}})
		return
	case r.Method == http.MethodPut && store != nil:
		if _, ok := store[name]; !ok {
			w.WriteHeader(400)
			w.Write([]byte(`{"code":40004,"msg":"` + strings.TrimSuffix(kind, "s") + ` ` + name + ` not found"}`))
			return
		}
		store[name] = body
	case r.Method == http.MethodPost && store != nil && name == "":
		store[body["name"].(string)] = body
	default:
		w.WriteHeader(404)
		return
	}
	w.Write([]byte(`{"msg":"OK"}`))
}

func exits(files ...string) string {
	var list []SlotExit
	for i, f := range files {
		provider := "surfshark"
		if strings.Contains(f, ".nv.") {
			provider = "nordvpn"
		}
		list = append(list, SlotExit{File: f, Provider: provider, IP: "203.0.113." + strconv.Itoa(i+1),
			Name: strings.SplitN(f, "_", 2)[0], User: "u", Password: "p"})
	}
	b, _ := json.Marshal(list)
	return string(b)
}

func askAnswers(t *testing.T, say func(e *Exit) error) *[]*Exit {
	t.Helper()
	var asked []*Exit
	var mu sync.Mutex
	old := exportAsk
	exportAsk = func(e *Exit, _ time.Duration) error {
		mu.Lock()
		asked = append(asked, e)
		mu.Unlock()
		return say(e)
	}
	t.Cleanup(func() { exportAsk = old })
	return &asked
}

// A Shadowsocks port per exit, each leaving by its own chain, with the
// password every device with the key works out the same way - and the
// exit's own port in its chain (Nord's proxies are on 89).
func TestExportSlotsOpenAPortPerExit(t *testing.T) {
	g, host, port := newFakeGost(t)
	asked := askAnswers(t, func(*Exit) error { return nil })
	out, err := ExportSlots(host, port, "api-pw", "", 8388, "chacha20-ietf-poly1305", "ss-pw",
		exits("de-fra.prod.surfshark.com_1.ovpn", "de-ber.nv.de1.proxy.nordvpn.com_2.ovpn"), 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Slots     []SlotSet `json:"slots"`
		Persisted bool      `json:"persisted"`
	}
	json.Unmarshal([]byte(out), &got)
	if len(got.Slots) != 2 || got.Slots[0].Port != SlotPortBase+1 || got.Slots[1].Port != SlotPortBase+2 || !got.Persisted {
		t.Fatalf("got %s", out)
	}
	svc := g.services["ss-loc-1"]
	h := svc["handler"].(map[string]any)
	auth := h["auth"].(map[string]any)
	if svc["addr"] != ":8401" || h["chain"] != "loc-1" || auth["password"] != ExportPassword("api-pw") || auth["password"] == "ss-pw" {
		t.Fatalf("slot 1's port: %v", svc)
	}
	node := g.chains["loc-2"]["hops"].([]any)[0].(map[string]any)["nodes"].([]any)[0].(map[string]any)
	if node["addr"] != "203.0.113.2:89" || node["name"] != "de-ber.nv.de1.proxy.nordvpn.com_2.ovpn" {
		t.Fatalf("nord's chain: %v", node)
	}
	// Each exit was asked first, through the server, on its own port.
	if len(*asked) != 2 {
		t.Fatalf("asked %d", len(*asked))
	}
	for _, e := range *asked {
		if e.Via == nil || (strings.Contains(e.Name, "nordvpn") && e.Port != NordProxyPort) {
			t.Fatalf("not asked through the server on its port: %+v", e)
		}
	}
	if ExportPassword("api-pw") != ExportPassword("api-pw") || ExportPassword("api-pw") == ExportPassword("other") {
		t.Fatal("the export password is not a function of the API password")
	}
}

// An exit with a slot keeps it - a file made earlier, on this phone or the
// desktop, goes on working - and a new one takes the lowest free number.
func TestExportSlotsKeepAnExitsSlot(t *testing.T) {
	g, host, port := newFakeGost(t)
	askAnswers(t, func(*Exit) error { return nil })
	g.chains["loc-1"] = map[string]any{"name": "loc-1", "hops": []any{map[string]any{"nodes": []any{map[string]any{"name": "other.ovpn"}}}}}
	g.chains["loc-3"] = map[string]any{"name": "loc-3", "hops": []any{map[string]any{"nodes": []any{map[string]any{"name": "b_2.ovpn"}}}}}
	out, err := ExportSlots(host, port, "api-pw", "", 8388, "chacha20-ietf-poly1305", "ss-pw",
		exits("a_1.ovpn", "b_2.ovpn"), 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out, `{"file":"a_1.ovpn","k":2,"port":8402}`) || !strings.Contains(out, `{"file":"b_2.ovpn","k":3,"port":8403}`) {
		t.Fatalf("got %s", out)
	}
}

// Nothing is set for an exit the server cannot reach or whose account is
// turned away: said by name, instead of a node that never connects.
func TestExportSlotsRefuseWhatCannotCarry(t *testing.T) {
	g, host, port := newFakeGost(t)
	askAnswers(t, func(e *Exit) error {
		if e.Addr == "203.0.113.1" {
			return errors.New(REFUSED)
		}
		return nil
	})
	_, err := ExportSlots(host, port, "api-pw", "", 8388, "m", "p", exits("a.x_1.ovpn", "b.x_2.ovpn"), 5*time.Second)
	if err == nil || !strings.Contains(err.Error(), "a.x turned the account away") {
		t.Fatalf("got %v", err)
	}
	askAnswers(t, func(e *Exit) error { return ErrFiltered })
	_, err = ExportSlots(host, port, "api-pw", "", 8388, "m", "p", exits("a.x_1.ovpn"), 5*time.Second)
	if err == nil || !strings.Contains(err.Error(), "can't reach a.x - from there it does not") {
		t.Fatalf("got %v", err)
	}
	if len(g.chains)+len(g.services) != 0 {
		t.Fatalf("something was set: %v %v", g.chains, g.services)
	}
	fx, _ := json.Marshal([]SlotExit{{File: "de.fx_1.ovpn", Provider: "firefox", IP: "1.1.1.1"}})
	if _, err := ExportSlots(host, port, "api-pw", "", 8388, "m", "p", string(fx), time.Second); err == nil ||
		!strings.Contains(err.Error(), "Firefox") {
		t.Fatalf("firefox: %v", err)
	}
}

// A server that will not save still has the slots: said, not failed.
func TestExportSlotsSayWhenNotSaved(t *testing.T) {
	g, host, port := newFakeGost(t)
	g.noSave = true
	askAnswers(t, func(*Exit) error { return nil })
	old := apiPause
	apiPause = 0
	t.Cleanup(func() { apiPause = old })
	out, err := ExportSlots(host, port, "api-pw", "", 8388, "m", "p", exits("a_1.ovpn"), 5*time.Second)
	if err != nil || !strings.Contains(out, `"persisted":false`) {
		t.Fatalf("got %s %v", out, err)
	}
}
