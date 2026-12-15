package core

import (
	"crypto/x509"
	"embed"
	"sync"
)

// Roots the exits' certificates chain to that an older phone may not carry.
//
// Surfshark's *.prod.surfshark.com is issued by GlobeSSL RSA DV SSL CA 2
// under Sectigo Public Server Authentication Root R46, a root from 2021.
// Android's store only gained it in later releases, so on an older phone
// every Surfshark exit failed its check with "certificate signed by unknown
// authority" and the whole list read as blocked. The root is added to the
// phone's own store here, never in place of it: anything the phone trusts
// still verifies, and nothing that chains to neither does.
//
// roots/*.pem come from the Mozilla bundle; the R46 file's SHA-256 is
// 7B:B6:47:A6:2A:EE:AC:88:BF:25:7A:A5:22:D0:1F:FE:A3:95:E0:AB:45:C7:3F:93:F6:56:54:EC:38:F2:5A:06.
//
// roots/mozilla-bundle.pem is that whole bundle (curl.se/ca/cacert.pem, the
// roots Firefox trusts for TLS). One root at a time did not hold: Surfshark
// needed Sectigo R46, Firefox's Fastly proxies needed Sectigo E46, and in
// December 2026 Fastly moved them to GlobalSign Root E46 and every Firefox
// exit on an older phone failed again with "does not verify". With the
// bundle, a provider moving to any public CA is already covered. Refresh it
// from curl.se when it is a year or two old; roots_test.go names the roots
// the exits are known to need.
//
//go:embed roots/*.pem
var extraRootFiles embed.FS

var (
	rootsOnce sync.Once
	rootsPool *x509.CertPool
)

// exitRoots is the platform's store plus extraRootFiles, built once.
func exitRoots() *x509.CertPool {
	rootsOnce.Do(func() {
		pool, err := x509.SystemCertPool()
		if err != nil || pool == nil {
			pool = x509.NewCertPool()
		}
		entries, _ := extraRootFiles.ReadDir("roots")
		for _, e := range entries {
			if pem, err := extraRootFiles.ReadFile("roots/" + e.Name()); err == nil {
				pool.AppendCertsFromPEM(pem)
			}
		}
		rootsPool = pool
	})
	return rootsPool
}
