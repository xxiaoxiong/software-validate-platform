//go:build linux

package main

import (
	"os"
	"testing"
)

func TestAdditionalPathsPreserveDefaults(t *testing.T) {
	b := NewBuilder("2026-12-15T00:00:00Z")
	dir := t.TempDir()
	collectStorage(b, []string{dir, "/tmp", dir + "/.", "relative"})
	count := map[string]int{}
	for _, f := range b.Facts() {
		count[f.FactKey]++
	}
	for _, path := range []string{"/", "/tmp", "/var", "/dev/shm", dir} {
		key := "storage.path." + path + ".fs"
		if count[key] != 1 {
			t.Errorf("%s count %d", key, count[key])
		}
	}
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != 0 || count["storage.path.relative.fs"] != 0 {
		t.Fatal("unexpected path handling")
	}
}
