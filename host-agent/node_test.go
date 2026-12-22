package main

import (
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

func TestDeleteRejectsDomainWhileCreateIsInProgress(t *testing.T) {
	const name = "vvp-test-creating"
	h := handler{node: &nodeState{Domains: map[string]*domainRecord{name: {Name: name, creating: true}}}}
	reply := httptest.NewRecorder()
	h.deleteDomain(reply, httptest.NewRequest(http.MethodDelete, "/v1/domains/"+name, nil), name)
	if reply.Code != http.StatusConflict || !strings.Contains(reply.Body.String(), "DOMAIN_CREATING") {
		t.Fatalf("delete while creating = %d %s", reply.Code, reply.Body.String())
	}
}

func TestX86BaselineIncludesRequiredExtendedFeatures(t *testing.T) {
	for _, baseline := range []string{"x86-64-v2", "x86-64-v3", "x86-64-v4"} {
		xml := cpuXML(CPUConfig{Mode: "baseline", Baseline: baseline}, "x86_64", "kvm", nil)
		if !strings.Contains(xml, "policy='require' name='lahf_lm'") {
			t.Fatalf("%s does not expose long-mode LAHF/SAHF", baseline)
		}
		policy := "require"
		if baseline == "x86-64-v2" {
			policy = "disable"
		}
		if !strings.Contains(xml, "policy='"+policy+"' name='abm'") {
			t.Fatalf("%s has incorrect LZCNT exposure", baseline)
		}
	}
}

func TestX86BootVideoDoesNotExposeGraphics(t *testing.T) {
	node := &nodeState{}
	rec := &domainRecord{Arch: "amd64", Virt: "kvm"}
	xml := buildDomainXML(rec, CPUConfig{Mode: "baseline", Baseline: "x86-64-v2"}, node)
	if !strings.Contains(xml, "<video><model type='vga'/></video>") || strings.Contains(xml, "<graphics") {
		t.Fatal("x86 firmware needs local emulated video without a graphics endpoint")
	}
}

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
