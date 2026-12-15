# Relay (ovpn-pin): read before changing anything

Things that have already broken more than once. Each one has a fix in the
code; break it again and the user sees the same bug again.

## Exit certificates: "the certificate at <ip> does not verify"

Providers move their exits to new CAs, and older Android phones lack newer
public roots. Go does not fetch a root the phone's store lacks. This has
already happened three times: Surfshark (Sectigo R46), Firefox/Fastly (Sectigo
E46), then Firefox/Fastly again (GlobalSign Root E46).

- Do not fix it by adding one root. The Go core already embeds Mozilla's whole
  bundle, `mobile/core/roots/mozilla-bundle.pem`, on top of the phone's store
  (`roots.go`). If a provider's root is missing from it, refresh the bundle
  from https://curl.se/ca/cacert.pem.
- Add every root a provider is known to chain to (its SHA-256) to
  `TestExitRootsCarryProvidersRoots` in `mobile/core/roots_test.go`.
- Desktop: `core/ovpn-proxy.py` `FASTLY_ROOT` carries the Fastly roots. Python
  on Windows sees only roots already in the store, so a new Fastly root goes
  there too.
- See what an exit serves: `openssl s_client -connect <ip>:<port> -servername
  <name> -alpn http/1.1 -showcerts`. Prove a fix with the embedded roots alone,
  without the system store. That is an old phone's worst case.

Details and history: `note.md`, "Exit certificates".

## Firefox VPN on Android

- `api.accounts.firefox.com` (Fastly) answers Go's TLS client with an empty
  406, whatever the headers. The account calls go through Android's own HTTPS
  (`PlatformHttps.kt`, wired in by `mobile/core/fxhttps.go`). Do not move them
  back into Go, and do not disguise Go as a browser.
- In `FirefoxLogin.kt`, never run the session trade inside the
  `LaunchedEffect(phase)` that sets `phase`: changing the key cancels it, and
  the window hangs on "Signed in as".
- `vpn.mozilla.org` and the server list do answer Go.

## Releasing Android

Pushing an `android-v*` tag builds, signs and publishes the APK in CI
(`.github/workflows/release.yml`). The tag must match `versionName` in
`android/app/build.gradle.kts`. A new class that Go calls into needs a
`-keep class * implements relay.<Interface>` line in
`android/app/proguard-rules.pro`, or R8 strips it from the release build.
