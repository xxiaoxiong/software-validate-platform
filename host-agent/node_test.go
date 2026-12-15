package main

import (
	"slices"
	"testing"
)

func TestIsolationRequiredForTCG(t *testing.T) {
	node := &nodeState{HostArch: "amd64", ARM64Emulator: true, ARM64Firmware: "AAVMF"}
	if len(node.capabilities().AllowedVirt) != 0 {
		t.Fatal("emulator alone does not establish isolation")
	}
	node.KVMAvailable = true
	advertised := node.capabilities()
	if !slices.Equal(advertised.AllowedVirt, []string{"kvm"}) || !slices.Equal(advertised.AllowedArch, []string{"amd64"}) {
		t.Fatal("ordinary KVM node must not advertise ARM emulation")
	}
	node.KVMAvailable = false
	node.Config.TCGIsolated = true
	if !slices.Equal(node.capabilities().AllowedVirt, []string{"tcg"}) {
		t.Fatal("isolated emulator missing")
	}
	node.ARM64Firmware = ""
	if len(node.capabilities().AllowedVirt) != 0 {
		t.Fatal("missing firmware should block TCG")
	}
}
