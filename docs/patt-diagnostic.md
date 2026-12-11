# Cloudflare / Patt diagnostic

**Historical official-Xray baseline:** This first implementation used the
official v26.7.28 binary and a four-suite profile. Its 56-edge result is not
a test of the current Patterniha engine or Free-Configs profile. See
[the PattN reference A/B diagnostic](patt-reference-ab.md) for the corrected,
gated test.

This is an isolated experiment. It does not edit `.state/tunnel.json`, change the
GOST client, select a production exit, or switch the Windows proxy. The Linux
server endpoint persists only until the cleanup command below.

## Current and diagnostic paths

The desktop tunnel uses local GOST HTTP listeners on `9090`-`9092`. GOST dials
a Cloudflare IPv4 on port 443 using WSS or mWSS, with the Relay domain in TLS
SNI and WebSocket Host. Nginx on the Relay server routes `/gw`, `/ex`, and
`/gwb` to loopback GOST listeners on `10000`-`10002`. `/ex` uses the selected
provider exit chain. The existing scanner treats unauthenticated
`GET /api/config` HTTP 401 as evidence that Cloudflare reached nginx and the
GOST API on `127.0.0.1:18080`.

The diagnostic path is:

```
local SOCKS client -> local Xray (owns TLS and WebSocket)
  -> selected Cloudflare IP:443 (SNI and Host = Relay domain)
  -> Cloudflare -> existing nginx domain, /ovpn-patt-test
  -> dedicated server Xray, 127.0.0.1:10004
  -> existing GOST API, 127.0.0.1:18080
  -> unauthenticated HTTP 401 from /api/config
```

The optional 64 KiB upload reaches a separate loopback receipt service on
`127.0.0.1:10005` through the same Xray path. It checks the received byte
count and SHA-256. The health probe reaches the GOST process, but does not
traverse the provider exit chain. A successful health probe establishes Relay
connectivity, not a fix for provider upload throttling.

The server Xray's default outbound is a blackhole. Its only allowed routes
are GOST health and upload receipt on loopback. The client Xray's only public
outbound destination is the selected Cloudflare IP; the domain is never its
TCP destination. During the active connection, the diagnostic inspects Xray's
established TCP peer with `netstat` or `ss`. If its only public peer cannot
be observed as the selected edge, the attempt is `INVALID_TEST_PATH` and
cannot count as working.

## Setup on the existing Linux Relay server

The script expects the nginx site written by `tunnel/install-server.sh` and
an active `gost.service`. It backs up that site, adds one marked location,
and starts two dedicated services. It does not restart GOST.

```sh
sudo bash tunnel/patt-server.sh setup abol-ton.online
```

The setup prints a UUID. On the Iranian client, save its printed JSON in
`.state/patt.json`. Keep the UUID private. The Windows release bundle stores
production state under `%LOCALAPPDATA%\Relay`; its `ovpn.cmd` detects that
location, so save the UUID in `%LOCALAPPDATA%\Relay\.state\patt.json` there.

Install the pinned official Xray v26.7.28 binary in a source checkout:

```sh
python3 tunnel/install-xray.py
```

On Windows:

```powershell
py -3 tunnel\install-xray.py
```

The installer checks the official release archive's SHA-256 before installing
`tunnel/xray` or `tunnel/xray.exe`. A public Windows desktop bundle includes
this verified binary.

## Client commands

Linux:

```sh
ovpn diagnose patt --help
ovpn diagnose patt --dry-run --edge 104.16.10.10
ovpn diagnose patt --max-success 4 --concurrency 10 --timeout 5
ovpn diagnose patt --verify-upload
```

Windows source checkout:

```powershell
windows\ovpn.cmd diagnose patt --dry-run --edge 104.16.10.10
windows\ovpn.cmd diagnose patt --max-success 4 --concurrency 10 --timeout 5
windows\ovpn.cmd diagnose patt --verify-upload
```

The release bundle has `ovpn.cmd` beside `Relay.exe`; use `ovpn.cmd diagnose
patt ...` there. The command needs Python 3 on Windows. `--edge` accepts only
addresses from the existing Cloudflare scanner's candidate pool. Without it,
the scan uses that pool and stops scheduling when four edges reach the complete
health path. Each edge runs `vanilla` first, then `patt-current`. Attempts are
bounded by `--timeout` and `--concurrency`. There is no upload in the scan.

`--dry-run` reads local configuration and prints the domain, candidates,
ports, endpoint, profiles, commands, and redacted generated Xray configs. It
does not start Xray or contact the server. Its first lines look like:

```
Domain: abol-ton.online
Cloudflare candidates: 104.16.10.10
Topology: local SOCKS -> Xray TLS/WebSocket -> selected Cloudflare IP:443 -> abol-ton.online/ovpn-patt-test -> nginx -> server Xray 127.0.0.1:10004 -> GOST API 127.0.0.1:18080
```

Results go to `runtime/diagnostics/patt-<timestamp>-<pid>.json`. The report
contains no UUID or tunnel/API password. Temporary client configs and
processes are removed on normal completion and Ctrl+C.

Example results:

```
104.16.10.10 vanilla: TLS_RESET (814ms), TCP=PASS 44ms, TLS=UNKNOWN, WS=UNKNOWN, Relay=UNKNOWN, health=None, actual_remote=UNOBSERVED
104.16.10.10 patt-current: WORKING (492ms), TCP=PASS 41ms, TLS=PASS, WS=PASS, Relay=PASS, health=HTTP 401, actual_remote=104.16.10.10
```

The TCP preflight is a separate connection. TLS, WebSocket, Relay, and health
are marked `PASS` only after the Xray connection returns the expected GOST
401. A timeout or failed upgrade may leave intermediate stages `UNKNOWN`; the
failure category uses the Xray log where possible. Xray starting or passing
`run -test` alone never produces `WORKING`.

## Supported Patt controls

The pinned Xray v26.7.28 build validates both profiles with `xray run -test`.
`patt-current` sets `fingerprint: unsafe`, meaning native Go TLS, not disabled
certificate verification. It sets four named TLS 1.2 cipher suites. Xray
does not use `cipherSuites` to control TLS 1.3 ciphers. The profile's
`streamSettings.finalmask.tcp` contains a `fragment` layer for `tlshello`
and a second for the first three TCP writes. Lengths, delays, and split
count live in `transport-profiles/patt-current.json`. Unknown profile fields
are rejected before Xray starts, and a rejected Xray Patt config is reported
as `UNSUPPORTED_PROFILE_FEATURE`. Xray's config test does not reject an
unknown cipher-suite name, so the diagnostic also checks names against an
explicit set of six Go TLS 1.2 suites before running Xray.

## Cleanup

On the Linux Relay host:

```sh
sudo bash tunnel/patt-server.sh cleanup abol-ton.online
# or, from the installed ovpn wrapper:
sudo ovpn diagnose patt cleanup --domain abol-ton.online
```

This stops and removes the two diagnostic services, removes only the marked
nginx location, reloads nginx, and removes diagnostic state and the binary if
setup installed it. GOST and existing production locations remain.

## Xray field references

- [TLS settings](https://xtls.github.io/en/config/transports/tls.html)
- [FinalMask settings](https://xtls.github.io/en/config/transports/finalmask.html)
- [WebSocket settings](https://xtls.github.io/en/config/transports/websocket.html)
- [Freedom redirect and final rules](https://xtls.github.io/en/config/outbounds/freedom.html)
- [Xray v26.7.28 release](https://github.com/XTLS/Xray-core/releases/tag/v26.7.28)
