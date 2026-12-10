# PattN reference A/B diagnostic (2026-09-26)

This is a diagnostic only. Production GOST, provider routing, and the server's
existing diagnostic endpoint are unchanged. The earlier 56-edge report is
retained under the label **official-xray baseline**; it is not a result for
the current PattN engine or profile.

## Sources and engines

- Latest inspected [PattN release 7.25.2-P28](https://github.com/patterniha/PattN/releases/tag/7.25.2-P28), source commit `ed090c08c0377d36fa64cae7e9421cb5a67af0dd`.
- Its [Windows package workflow](https://github.com/patterniha/PattN/blob/7.25.2-P28/.github/workflows/package-zip.yml) replaces the upstream core with the latest `patterniha/Xray-core` asset available at packaging time. The published `PattN-windows-64.zip` SHA-256 is `24b1a845748822a5c01e7c3abb711dc4d84c1581f956cd4b84c3c86ecfba1f3b`.
- The Xray binary extracted from that archive reports `Xray 26.9.13 ... 67191ff (go1.27.1 windows/amd64)` and has SHA-256 `2134ebcc714b7da77df6da5c0eeabc732c1c9fdedf6e8620805594128c2a3b0f`. It matches the binary in [Patterniha Xray release v26.9.13](https://github.com/patterniha/Xray-core/releases/tag/v26.9.13), source commit `67191ffced1a148c9220967abd0554c7e8f859c6`, whose archive SHA-256 is `b628b8a56c830efeaedc32aa9902061eb4abdf41a90008686001934b61ac5024`.
- The official baseline remains `XTLS/Xray-core` v26.7.28, binary SHA-256 `1d9674327972a21afd4c906a7a72bb0856935aa9e0227c87f34f03d11a88bddf`.

The PattN source parses `fp`, `cs`, `fm`, and ALPN from the share link and
passes them to Xray as `tlsSettings.fingerprint`, `cipherSuites`,
`streamSettings.finalmask`, and `tlsSettings.alpn`. Its fork also disables an
outbound transport-security validation and adds a `sockopt.dialMode` field.
The fragment implementation in the PattN-bundled fork and official v26.7.28
is byte-for-byte identical. The fork's version also includes upstream changes
after v26.7.28, so a difference between these two binaries alone would not
identify a fork-only patch.

## Exact current profile

The [Free-Configs commit `bd7afcd6a9f1e5c69c8a8bed147c54e737580db5`](https://github.com/patterniha/Free-Configs/commit/bd7afcd6a9f1e5c69c8a8bed147c54e737580db5) has 16 TLS/WebSocket entries. All 16 have the same `fp=unsafe`, 13-suite `cs`, and two-layer `fm`. ALPN is absent in eight entries, `http/1.1` in seven, and `h3,+h2,+http/1.1` in one. We chose [line 39](https://github.com/patterniha/Free-Configs/blob/bd7afcd6a9f1e5c69c8a8bed147c54e737580db5/configs.txt#L39): VLESS, Cloudflare IP `188.114.97.6`, TLS, WebSocket, and explicit `http/1.1`. This IP belongs to [Cloudflare's published `188.114.96.0/20` range](https://www.cloudflare.com/ips-v4).

The exact `fp`, ordered `cs`, `fm`, and selected ALPN are in
[`transport-profiles/patt-reference-current.json`](../transport-profiles/patt-reference-current.json).
The old `patt-current.json` was incomplete: it had four TLS 1.2 suites rather
than the current 13-suite list, different fragment lengths/delays, no zero
length, and a different second-layer packet selector. It must not be used as
the current Patt result.

The only JSON adaptations are the names required by Xray (`fp` to
`fingerprint`, `cs` to `cipherSuites`, `fm` to `finalmask`) and converting the
single ALPN string to a one-element JSON array. The ordered cipher string and
every finalMask value, including `0`, are preserved. PattN's `headerType=none`
is not emitted in its WebSocket settings, and our generated WebSocket config
likewise omits it. The public node credential is used only in temporary Xray
configuration and is never placed in the report.

## Zero-length `tlshello`

Both inspected `fragment/conn.go` files are identical (SHA-256
`724d1eec92e2fef12f9589230d7b8b3f205725458a0553c3d89ae51b005ec7fc`).
Their `tlshello` branch does not treat a zero length as an idle. If that
branch processes the first TLS write, it creates a five-byte TLS handshake
record with length zero. Because the reference mask has `delays=["0"]`, the
implementation merges that empty record and subsequent fragment records into
one underlying write. The Patterniha fork makes no change to this code.

The compiled Xray config contains both masks and the zero length. A local
loopback capture of a VLESS/WebSocket dial nonetheless observed a single
unfragmented ClientHello record of length 1499 from **both** binaries with
the exact mask, identical to an unmasked control. This does not prove an
empty record reached Cloudflare on the reference attempt. The difference
between the code path and that loopback observation remains unresolved; do
not claim a verified on-wire zero-length record or an idle delay.

## Gated network result

Run from the Windows source checkout:

```powershell
python tunnel/install-xray.py
python tunnel/install-patt-xray.py
windows\ovpn.cmd diagnose patt ab
```

The A/B runner fetches the selected entry from the pinned Free-Configs commit
and makes only an HTTPS connectivity request to `https://cp.cloudflare.com/`
through that public node. The public proxy carries no user traffic. It tests
the PattN core first, then the official baseline. It records the actual Xray
public TCP peer using the OS TCP table and redacts credentials and WebSocket
path from Xray logs.

| Reference line 39 | Result | Last proven stage |
|---|---|---|
| PattN core v26.9.13 | `TLS_OR_WS_RESET` | TCP connection to `188.114.97.6:443` |
| Official core v26.7.28 | `TLS_OR_WS_RESET` | TCP connection to `188.114.97.6:443` |

Both attempts had an established public peer at the selected Cloudflare IP.
Xray reported a forced close while dialing WSS. Neither returned an HTTP
status from the WebSocket upgrade or `cp.cloudflare.com`. User-mode TCP
observation cannot locate the reset precisely between TLS ClientHello and
WebSocket upgrade, so those stages remain `UNKNOWN` in the report. No packet
payloads were captured.

**RESULT A:** This one current public reference node did not work from this
Windows client network using the actual PattN engine. That provides no
evidence that current Patt works here, but it does not establish that all
Patterniha nodes or the method fail. The gated runner therefore made **zero**
new requests to `abol-ton.online` and ran no upload test. Keep production
unchanged. A healthy reference node from this network is needed before the
two-edge endpoint matrix can establish RESULT B/C/D/E.

The server endpoint installed during the previous diagnostic remains
available. Its cleanup command, when finished with it, is:

```sh
sudo bash /opt/ovpn-pin/tunnel/patt-server.sh cleanup abol-ton.online
```
