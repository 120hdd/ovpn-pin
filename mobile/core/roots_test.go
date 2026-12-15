package core

import (
	"crypto/sha256"
	"crypto/x509"
	"encoding/pem"
	"fmt"
	"testing"
)

// The embedded root is the one the comment in roots.go names, and it lands
// in the pool the exit check uses.
func TestExitRootsCarrySectigoR46(t *testing.T) {
	raw, err := extraRootFiles.ReadFile("roots/sectigo-public-server-r46.pem")
	if err != nil {
		t.Fatal(err)
	}
	block, _ := pem.Decode(raw)
	if block == nil {
		t.Fatal("no PEM block")
	}
	sum := fmt.Sprintf("%X", sha256.Sum256(block.Bytes))
	if sum != "7BB647A62AEEAC88BF257AA522D01FFEA395E0AB45C73F93F65654EC38F25A06" {
		t.Fatalf("fingerprint %s", sum)
	}
	c, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	// A certificate it signed would verify against the pool; the cheap
	// proof is that the root itself does.
	if _, err := c.Verify(x509.VerifyOptions{Roots: exitRoots()}); err != nil {
		t.Fatalf("R46 not in the exit roots: %v", err)
	}
}

// The roots the providers' exits are known to chain to, each in the pool by
// its SHA-256 - whatever the phone's own store lacks. When a provider moves
// to another CA, its root goes here (and the bundle is refreshed if it lacks
// it); see roots.go.
func TestExitRootsCarryProvidersRoots(t *testing.T) {
	want := map[string]string{
		// Surfshark: GlobeSSL under Sectigo.
		"7BB647A62AEEAC88BF257AA522D01FFEA395E0AB45C73F93F65654EC38F25A06": "Sectigo Public Server Authentication Root R46",
		// Firefox VPN (Fastly), until 2026-12.
		"C90F26F0FB1B4018B22227519B5CA2B53E2CA5B3BE5CF18EFE1BEF47380C5383": "Sectigo Public Server Authentication Root E46",
		// Firefox VPN (Fastly), from 2026-12.
		"CBB9C44D84B8043E1050EA31A69F514955D7BFD2E2C6B49301019AD61D9F5058": "GlobalSign Root E46",
	}
	have := map[string]bool{}
	entries, _ := extraRootFiles.ReadDir("roots")
	for _, e := range entries {
		rest, _ := extraRootFiles.ReadFile("roots/" + e.Name())
		for {
			var block *pem.Block
			block, rest = pem.Decode(rest)
			if block == nil {
				break
			}
			have[fmt.Sprintf("%X", sha256.Sum256(block.Bytes))] = true
			if c, err := x509.ParseCertificate(block.Bytes); err == nil {
				if _, err := c.Verify(x509.VerifyOptions{Roots: exitRoots()}); err != nil && want[fmt.Sprintf("%X", sha256.Sum256(block.Bytes))] != "" {
					t.Errorf("%s is embedded but not in the exit roots: %v", c.Subject.CommonName, err)
				}
			}
		}
	}
	for sum, name := range want {
		if !have[sum] {
			t.Errorf("%s (%s) is not embedded", name, sum)
		}
	}
}
