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
