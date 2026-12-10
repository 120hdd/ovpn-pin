package relay

import (
	"encoding/json"
	"errors"
	"sort"
	"sync"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// Multi connection across the bridge: one proxy per port on 127.0.0.1, each
// with one exit behind it. What it is for is core/multi.go's story; these are
// the calls the screen and its service need. Package-level rather than on a
// Client, because they outlive any one tunnel and need none.

var (
	portMu  sync.Mutex
	portsUp = map[int]*core.LANProxy{}
	// portWays are the relay servers ports started through it hold open,
	// closed with their port.
	portWays = map[int]core.ServerWay{}
)

// MaxPortProxies is the most ports at once, as on the desktop: each one signs
// in to the account on its own, and a provider can lock an account that
// holds too many.
const MaxPortProxies = 12

// StartPortProxy serves the exit at addr (pinned IPv4), whose certificate
// must serve name, on 127.0.0.1:port - HTTP and SOCKS5 on the same port.
// Already serving that port: the old one is replaced.
func StartPortProxy(port int, addr, name, user, password string) error {
	return startPort(port, core.NewExit(addr, name, user, password), nil)
}

// StartPortProxyThrough is StartPortProxy with the exit reached through the
// user's own server: cfg's single way (the one that leaves at the server),
// asked for the exit's address, with the TLS to the exit inside it. The line
// sees only the server; the exit sees the server's address. The desktop's
// Multi "relay" switch.
func StartPortProxyThrough(port int, addr, name, user, password string, cfg *ServerConfig) error {
	if cfg == nil || cfg.Domain == "" {
		return errors.New("add your relay key first")
	}
	single := *cfg
	single.Mode = string(core.ModeSingle)
	srv := single.server()
	e := core.NewExit(addr, name, user, password)
	e.Via = srv
	return startPort(port, e, srv)
}

func startPort(port int, e *core.Exit, way core.ServerWay) (err error) {
	defer func() {
		if err != nil && way != nil {
			way.Close()
		}
	}()
	addr, name := e.Addr, e.Name
	if port < 1024 || port > 65535 {
		return errors.New("use a port from 1024 to 65535")
	}
	if addr == "" || name == "" {
		return errors.New("that server is not pinned to an address")
	}
	stopPort(port)
	portMu.Lock()
	n := len(portsUp)
	portMu.Unlock()
	if n >= MaxPortProxies {
		return errors.New("at most 12 at once")
	}
	ln, err := core.ListenLoopback(port)
	if err != nil {
		return errors.New("something else is listening on that port - choose another")
	}
	p := core.NewPortProxy(e)
	if err := p.Serve(ln); err != nil {
		return err
	}
	portMu.Lock()
	portsUp[port] = p
	if way != nil {
		portWays[port] = way
	}
	portMu.Unlock()
	return nil
}

// StopPortProxy stops one port. Safe when it is not running.
func StopPortProxy(port int) { stopPort(port) }

func stopPort(port int) {
	portMu.Lock()
	p, way := portsUp[port], portWays[port]
	delete(portsUp, port)
	delete(portWays, port)
	portMu.Unlock()
	if p != nil {
		p.Close()
	}
	if way != nil {
		way.Close()
	}
}

// StopAllPortProxies stops every port.
func StopAllPortProxies() {
	portMu.Lock()
	all, ways := portsUp, portWays
	portsUp, portWays = map[int]*core.LANProxy{}, map[int]core.ServerWay{}
	portMu.Unlock()
	for _, p := range all {
		p.Close()
	}
	for _, w := range ways {
		w.Close()
	}
}

// PortProxiesJSON is [{"port":9101,"clients":2}, ...], by port - cheap enough
// to ask every second or two while the screen is open.
func PortProxiesJSON() string {
	type row struct {
		Port    int `json:"port"`
		Clients int `json:"clients"`
	}
	portMu.Lock()
	out := make([]row, 0, len(portsUp))
	for port, p := range portsUp {
		out = append(out, row{port, p.Clients()})
	}
	portMu.Unlock()
	sort.Slice(out, func(i, j int) bool { return out[i].Port < out[j].Port })
	b, _ := json.Marshal(out)
	return string(b)
}
