// Command relay-tunnel is the desktop's client for the upstream relay's
// WebSocket way in: the three local HTTP proxies gost used to provide, made
// from the Android app's own client instead of gost.
//
// Why it exists: Windows Defender quarantines gost.exe on sight
// (Trojan:Win32/Qwexlafiba!rfn - a machine-learning verdict on a tunnelling
// tool), and with it gone the relay could not start at all. This speaks the
// same thing to the same server - TLS, a WebSocket upgrade, smux v1, one
// CONNECT per stream with Basic relay:<password> - because it is the code the
// phone already connects with (see tunnelclient.go).
//
//	single  127.0.0.1:9090  exits at the server            /gw,  multiplexed
//	multi   127.0.0.1:9091  exits at the server's exit     /ex,  multiplexed
//	bulk    127.0.0.1:9092  exits at the server            /gwb, one socket each
//
// The password comes in the environment (RELAY_TUNNEL_PASSWORD), not on the
// command line, where every process on the machine could read it.
//
//	relay-tunnel -domain 203.0.113.7 -pin <sha256> -bypass "*.ir,10.0.0.0/8"
package main

import (
	"context"
	"flag"
	"fmt"
	"net"
	"os"
	"os/signal"
	"strings"
	"time"

	"github.com/ERelay/ovpn-pin/mobile/core"
)

// backend is one mode's way out, as LANProxy wants it.
type backend struct {
	server *core.TunnelServer
	bypass *bypass
}

func (b backend) Open(target string, timeout time.Duration) (net.Conn, []byte, error) {
	return b.server.Open(target, timeout)
}

func (b backend) Straight(host string) bool { return b.bypass.match(host) }

func (b backend) DialStraight(ctx context.Context, target string, timeout time.Duration) (net.Conn, error) {
	d := net.Dialer{Timeout: timeout}
	return d.DialContext(ctx, "tcp", target)
}

func (b backend) Hosts() *core.Hosts { return nil }

// bypass is TUNNEL_BYPASS from core/ovpn-proxy.py, handed over on the
// command line so there is still one copy of it: destinations that go
// straight out rather than abroad and back.
type bypass struct {
	nets     []*net.IPNet
	names    map[string]bool
	suffixes []string
}

func parseBypass(list string) *bypass {
	b := &bypass{names: map[string]bool{}}
	for _, e := range strings.Split(list, ",") {
		e = strings.ToLower(strings.TrimSpace(e))
		switch {
		case e == "":
		case strings.Contains(e, "/"):
			if _, n, err := net.ParseCIDR(e); err == nil {
				b.nets = append(b.nets, n)
			}
		case net.ParseIP(e) != nil:
			ip := net.ParseIP(e)
			bits := 32
			if ip.To4() == nil {
				bits = 128
			}
			b.nets = append(b.nets, &net.IPNet{IP: ip, Mask: net.CIDRMask(bits, bits)})
		case strings.HasPrefix(e, "*.") || strings.HasPrefix(e, "."):
			b.suffixes = append(b.suffixes, strings.TrimLeft(e, "*."))
		default:
			b.names[e] = true
		}
	}
	return b
}

func (b *bypass) match(host string) bool {
	host = strings.ToLower(strings.TrimSuffix(host, "."))
	if ip := net.ParseIP(host); ip != nil {
		for _, n := range b.nets {
			if n.Contains(ip) {
				return true
			}
		}
		return false
	}
	if b.names[host] {
		return true
	}
	for _, s := range b.suffixes {
		if host == s || strings.HasSuffix(host, "."+s) {
			return true
		}
	}
	return false
}

func main() {
	domain := flag.String("domain", "", "the server: a name, or an address")
	port := flag.Int("port", 443, "the TLS port the server listens on")
	pin := flag.String("pin", "", "the server's certificate SHA-256, for a server by address")
	edges := flag.String("edges", "", "Cloudflare addresses to dial, quickest first, comma-separated")
	byp := flag.String("bypass", "", "destinations that go straight out, comma-separated")
	single := flag.Int("single", 9090, "local port for single")
	multi := flag.Int("multi", 9091, "local port for multi")
	bulk := flag.Int("bulk", 9092, "local port for bulk")
	flag.Parse()

	password := os.Getenv("RELAY_TUNNEL_PASSWORD")
	if *domain == "" || password == "" {
		fmt.Fprintln(os.Stderr, "need -domain, and the password in RELAY_TUNNEL_PASSWORD")
		os.Exit(2)
	}
	var edgeList []string
	for _, e := range strings.Split(*edges, ",") {
		if e = strings.TrimSpace(e); e != "" {
			edgeList = append(edgeList, e)
		}
	}
	skip := parseBypass(*byp)

	modes := []struct {
		mode core.TunnelMode
		port int
	}{{core.ModeSingle, *single}, {core.ModeMulti, *multi}, {core.ModeBulk, *bulk}}
	var proxies []*core.LANProxy
	for _, m := range modes {
		srv := core.NewTunnelServer(*domain, password, edgeList, m.mode)
		srv.Port = *port
		srv.Pin = strings.ToLower(*pin)
		p := core.NewLANProxy(backend{srv, skip}, "")
		p.LoopbackOnly()
		ln, err := core.ListenLoopback(m.port)
		if err != nil {
			fmt.Fprintf(os.Stderr, "%s: cannot listen on 127.0.0.1:%d: %v\n", m.mode, m.port, err)
			os.Exit(1)
		}
		if err := p.Serve(ln); err != nil {
			fmt.Fprintf(os.Stderr, "%s: %v\n", m.mode, err)
			os.Exit(1)
		}
		proxies = append(proxies, p)
	}
	fmt.Printf("relay-tunnel: %s:%d on 127.0.0.1:%d/%d/%d\n", *domain, *port, *single, *multi, *bulk)

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt)
	<-stop
	for _, p := range proxies {
		p.Close()
	}
}
