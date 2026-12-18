package core

// Exporting through the relay: a Shadowsocks port on the server per exit.
//
// The phone file used to put a `detour` to a relay node on every exit.
// Clients that import a profile as a list of nodes - Hiddify, v2rayNG,
// NekoBox - drop the detour, so each exit was dialled straight from the
// phone with its upload throttled as before, and the relay sat beside them
// as a node that leaves in Iran.
//
// Now each exported exit gets a slot on the server, set through its API with
// the key's API password - nothing else is needed, so any device holding the
// key can do it: a gost chain loc-<k> to that exit, with the exit's own
// provider login, and a Shadowsocks service on SlotPortBase+k that leaves by
// that chain. A node in the file is one plain Shadowsocks server. The same
// slots, ports and password as the desktop's (app/tunnel.py set_slot,
// app/main.py _export_slots), so a file made on either keeps working when
// the other exports.

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

// SlotPortBase + k is slot k's Shadowsocks port on the server; SlotMax is how
// many there can be. Clear of the key's own ports (8388-8390).
const (
	SlotPortBase = 8400
	SlotMax      = 32
)

// exportAskWidth is how many exits are signed in to at once, from the
// server, before an export: a few, so a provider does not read it as one
// address hammering its logins.
const exportAskWidth = 4

// ExportPassword is the password of the server's export ports. Derived from
// the API password rather than made up on each device, so every device with
// the key sets the same one: a slot one device set and another reuses keeps
// the password the first device's file holds. Not the key's Shadowsocks
// password either - that opens the ports this app connects through, one of
// them leaving by whichever exit, with whichever account, it last used.
func ExportPassword(apiPassword string) string {
	m := hmac.New(sha256.New, []byte(apiPassword))
	m.Write([]byte("relay-export-ss"))
	return base64.RawURLEncoding.EncodeToString(m.Sum(nil))[:24]
}

// SlotExit is one exit to export, as the app hands it in.
type SlotExit struct {
	File     string `json:"file"`
	Provider string `json:"provider"`
	IP       string `json:"ip"`
	Name     string `json:"name"`
	User     string `json:"user"`
	Password string `json:"password"`
}

// SlotSet is one exit's slot, for the file.
type SlotSet struct {
	File string `json:"file"`
	K    int    `json:"k"`
	Port int    `json:"port"`
}

// exportAsk is how an exit is asked, from the server, whether it takes its
// account; a variable so the tests need no server.
var exportAsk = func(e *Exit, timeout time.Duration) error {
	_, err := Ask(e, timeout)
	return err
}

// ExportSlots sets a slot on the server for each exit in exitsJSON (a list
// of SlotExit) and returns {"slots": [SlotSet...], "persisted": bool}.
//
// First, each exit is signed in to once from the server - dialled through
// the key's Shadowsocks port that leaves there (ssPort, ssMethod,
// ssPassword) - with its own account: an exit the server cannot reach, or an
// account the provider turns away, is a node that never connects, and is
// said by name instead of written into a file. 2026-12-16: a Surfshark slot
// set with a password the account no longer had came up, listened, and cut
// every connection.
//
// An exit that already has a slot keeps it, so a file made earlier goes on
// working; a new one takes the lowest number nobody holds. The running
// configuration is then saved, so the slots outlive a restart - and when
// that fails the slots still work until one, which persisted says.
func ExportSlots(host string, port int, apiPassword, pin string,
	ssPort int, ssMethod, ssPassword, exitsJSON string, timeout time.Duration) (string, error) {

	var exits []SlotExit
	if err := json.Unmarshal([]byte(exitsJSON), &exits); err != nil || len(exits) == 0 {
		return "", errors.New("choose at least one server")
	}
	for _, e := range exits {
		if e.Provider == "firefox" {
			return "", fmt.Errorf("%s is Firefox VPN, which can't be put in a phone's file: its pass runs out in minutes. Leave it out", short(e.File))
		}
	}

	// From the server, with the account.
	way := NewShadowsocksServer(host, ssPort, ssMethod, ssPassword)
	errs := make([]error, len(exits))
	var wg sync.WaitGroup
	gate := make(chan struct{}, exportAskWidth)
	for i, x := range exits {
		wg.Add(1)
		go func(i int, x SlotExit) {
			defer wg.Done()
			gate <- struct{}{}
			defer func() { <-gate }()
			e := NewExit(x.IP, x.Name, x.User, x.Password)
			e.Port = ProxyPortFor(x.Provider)
			e.Via = way
			errs[i] = exportAsk(e, timeout)
		}(i, x)
	}
	wg.Wait()
	var refused, dead []string
	for i, err := range errs {
		switch {
		case err == nil:
		case err.Error() == REFUSED:
			refused = append(refused, short(exits[i].File))
		default:
			dead = append(dead, short(exits[i].File))
		}
	}
	if len(refused) > 0 {
		return "", fmt.Errorf("%s turned the account away - its saved password is not one the provider takes any more. Sign in again in Accounts, or leave %s out",
			strings.Join(refused, ", "), itThem(len(refused)))
	}
	if len(dead) > 0 {
		verb := "they do"
		if len(dead) == 1 {
			verb = "it does"
		}
		return "", fmt.Errorf("your server can't reach %s - from there %s not complete a handshake. Leave %s out, or export Straight",
			strings.Join(dead, ", "), verb, itThem(len(dead)))
	}

	// The slots the server holds now, by the exit each chain was set to.
	have, err := serverSlots(host, port, apiPassword, pin, timeout)
	if err != nil {
		return "", fmt.Errorf("your relay would not say which exits it holds: %w", err)
	}
	used := map[int]bool{}
	for _, k := range have {
		used[k] = true
	}
	password := ExportPassword(apiPassword)
	out := make([]SlotSet, 0, len(exits))
	for _, x := range exits {
		k, ok := have[x.File]
		if !ok {
			for n := 1; n <= SlotMax; n++ {
				if !used[n] {
					k = n
					break
				}
			}
			if k == 0 {
				return "", fmt.Errorf("all %d export places on your server are taken by other exits", SlotMax)
			}
			used[k] = true
			have[x.File] = k
		}
		chain := "loc-" + strconv.Itoa(k)
		addr := net.JoinHostPort(x.IP, strconv.Itoa(ProxyPortFor(x.Provider)))
		if err := putOrPost(host, port, apiPassword, pin, "chains", chain,
			chainBody(chain, addr, x.User, x.Password, x.File, x.Name), timeout); err != nil {
			return "", fmt.Errorf("your relay would not take %s: %w", short(x.File), err)
		}
		listen := SlotPortBase + k
		service, _ := json.Marshal(map[string]any{
			"name": "ss-" + chain,
			"addr": ":" + strconv.Itoa(listen),
			"handler": map[string]any{"type": "ss", "chain": chain,
				"auth": map[string]any{"username": ssMethod, "password": password}},
			"listener": map[string]any{"type": "tcp"},
		})
		if err := putOrPost(host, port, apiPassword, pin, "services", "ss-"+chain,
			service, timeout); err != nil {
			return "", fmt.Errorf("your relay would not open a port for %s: %w", short(x.File), err)
		}
		out = append(out, SlotSet{File: x.File, K: k, Port: listen})
	}
	persisted := PersistServer(host, port, apiPassword, pin, timeout) == nil
	b, _ := json.Marshal(map[string]any{"slots": out, "persisted": persisted})
	return string(b), nil
}

// serverSlots is {exit file: k} for every loc-<k> chain on the server.
func serverSlots(host string, port int, apiPassword, pin string, timeout time.Duration) (map[string]int, error) {
	body, err := ServerAPI(host, port, apiPassword, pin, http.MethodGet, "config/chains", nil, timeout)
	if err != nil {
		return nil, err
	}
	var got struct {
		Data struct {
			List []struct {
				Name string `json:"name"`
				Hops []struct {
					Nodes []struct {
						Name string `json:"name"`
					} `json:"nodes"`
				} `json:"hops"`
			} `json:"list"`
		} `json:"data"`
	}
	if err := json.Unmarshal(body, &got); err != nil {
		return nil, errors.New("its answer was not the list it should be")
	}
	out := map[string]int{}
	for _, c := range got.Data.List {
		if !strings.HasPrefix(c.Name, "loc-") || len(c.Hops) == 0 || len(c.Hops[0].Nodes) == 0 {
			continue
		}
		k, err := strconv.Atoi(c.Name[4:])
		if err != nil || k < 1 {
			continue
		}
		out[c.Hops[0].Nodes[0].Name] = k
	}
	return out, nil
}

// chainBody is one chain with one exit in it, at addr - the exit's own
// port: NordVPN's proxies are on 89, not 443. tlsName is the name the exit's
// certificate serves (exitChainTLS).
func chainBody(chain, addr, user, password, name, tlsName string) []byte {
	b, _ := json.Marshal(map[string]any{
		"name": chain,
		"hops": []any{map[string]any{"name": "exit", "nodes": []any{map[string]any{
			"name":      name,
			"addr":      addr,
			"connector": map[string]any{"type": "http", "auth": map[string]any{"username": user, "password": password}},
			"dialer":    map[string]any{"type": "tls", "tls": exitChainTLS(tlsName)},
		}}}},
	})
	return b
}

// putOrPost replaces a chain or service by name, or adds it when the server
// has none by that name. gost says "none" with a 404 or - for a chain,
// measured 2026-12-16 - a 400 "chain loc-1 not found".
func putOrPost(host string, port int, apiPassword, pin, kind, name string, body []byte, timeout time.Duration) error {
	_, err := ServerAPI(host, port, apiPassword, pin, http.MethodPut, "config/"+kind+"/"+name, body, timeout)
	if err == nil {
		return nil
	}
	msg := err.Error()
	missing := strings.Contains(msg, "answered 404") ||
		(strings.Contains(msg, "answered 400") && strings.Contains(msg, "not found")) ||
		strings.Contains(msg, "has no exported locations")
	if !missing {
		return err
	}
	_, err = ServerAPI(host, port, apiPassword, pin, http.MethodPost, "config/"+kind, body, timeout)
	return err
}

// short is a config file as a person reads it: de-fra.prod.surfshark.com.
func short(file string) string {
	if i := strings.Index(file, "_"); i > 0 {
		return file[:i]
	}
	return file
}

func itThem(n int) string {
	if n == 1 {
		return "it"
	}
	return "them"
}
