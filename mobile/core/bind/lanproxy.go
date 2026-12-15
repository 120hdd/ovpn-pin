package relay

import (
	"encoding/json"
	"errors"
	"net"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// Sharing the connection with other devices on the same network, across the
// bridge. What it does and why is lanproxy.go's story in core; this is only
// the three calls the screen needs.

type lanState struct {
	On      bool     `json:"on"`
	Port    int      `json:"port"`
	Addrs   []string `json:"addrs"`
	Clients int      `json:"clients"`
}

// StartLANShare starts the proxy on port and answers with where to point the
// other device: {"addrs":["192.168.1.23", ...],"port":8877}. An empty
// password leaves it open to anyone on the network; with one, HTTP clients
// give it as the proxy password for the user "relay".
//
// An error when no tunnel is up - there would be nothing to share - or when
// the port is taken. Already sharing: the old one is replaced, so changing
// the port or the password is the same call.
func (c *Client) StartLANShare(port int, password string) (string, error) {
	if port < 1 || port > 65535 {
		return "", errors.New("that is not a port")
	}
	c.mu.Lock()
	t, old := c.tunnel, c.lan
	c.lan = nil
	c.mu.Unlock()
	if old != nil {
		old.Close()
	}
	if t == nil {
		return "", errors.New("no tunnel is up")
	}
	be := t.LANBackend()
	if be == nil {
		return "", errors.New("sharing needs a tunnel, which this platform does not have")
	}
	p := core.NewLANProxy(be, password)
	if err := p.Start(port); err != nil {
		return "", err
	}

	c.mu.Lock()
	if c.tunnel != t {
		// The tunnel went away while the port was being opened.
		c.mu.Unlock()
		p.Close()
		return "", errors.New("the tunnel stopped")
	}
	c.lan = p
	c.mu.Unlock()

	out, _ := json.Marshal(struct {
		Addrs []string `json:"addrs"`
		Port  int      `json:"port"`
	}{core.LocalAddrs(), p.Port()})
	return string(out), nil
}

// StopLANShare stops sharing. Safe when it is not on.
func (c *Client) StopLANShare() {
	c.mu.Lock()
	p := c.lan
	c.lan = nil
	c.mu.Unlock()
	if p != nil {
		p.Close()
	}
}

// LANShareJSON is {"on":bool,"port":n,"addrs":[...],"clients":n} - cheap
// enough to ask every few seconds while the screen is open.
func (c *Client) LANShareJSON() string {
	c.mu.Lock()
	p := c.lan
	c.mu.Unlock()
	st := lanState{Addrs: []string{}}
	if p != nil {
		st.On, st.Port, st.Clients = true, p.Port(), p.Clients()
		st.Addrs = core.LocalAddrs()
	}
	b, _ := json.Marshal(st)
	return string(b)
}

// StartPageProxy opens a proxy for one window of this app's own - a provider's
// sign-in page - and answers its port: 127.0.0.1:port speaks HTTP and SOCKS5,
// and whatever reaches it leaves by the way out that is carrying now.
//
// This is the one thing the app cannot do for itself. Android leaves this
// process out of its own tunnel (it has to, or the socket to the exit would
// loop), so a WebView here goes out on the bare line - the very line that
// cannot reach NordVPN, which is why someone is using Relay to sign in. The
// API calls already get through (core.Fetch goes via the live way); a page
// has no such hook, so it is handed a proxy to point at instead.
//
// Loopback only, no password: nothing but this device can ask, and nothing of
// the LAN share's settings (port, password, who may join) is touched, so
// signing in does not depend on, or disturb, whether sharing is on.
//
// An error when no tunnel is up - there is nothing for a page to borrow - or
// when this platform has no tunnel at all. Already open: the old one is
// replaced, so a second window never inherits the first one's port.
func (c *Client) StartPageProxy() (int, error) {
	c.mu.Lock()
	t, old := c.tunnel, c.page
	c.page = nil
	c.mu.Unlock()
	if old != nil {
		old.Close()
	}
	if t == nil {
		return 0, errors.New("no tunnel is up")
	}
	be := t.LANBackend()
	if be == nil {
		return 0, errors.New("a page proxy needs a tunnel, which this platform does not have")
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	p := core.NewLANProxy(be, "")
	p.LoopbackOnly()
	if err := p.Serve(ln); err != nil {
		return 0, err
	}

	c.mu.Lock()
	if c.tunnel != t {
		// The tunnel went away while the port was being opened.
		c.mu.Unlock()
		p.Close()
		return 0, errors.New("the tunnel stopped")
	}
	c.page = p
	c.mu.Unlock()
	return p.Port(), nil
}

// StopPageProxy closes the page's proxy. Safe when it is not open.
func (c *Client) StopPageProxy() {
	c.mu.Lock()
	p := c.page
	c.page = nil
	c.mu.Unlock()
	if p != nil {
		p.Close()
	}
}
