package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func TestActualLimitedBackupVolume(t *testing.T) {
	root := os.Getenv("LANTERN_TEST_SMALL_VOLUME")
	if root == "" {
		t.Skip("provide an isolated tiny test-only volume")
	}
	if !strings.HasPrefix(root, "/tmp/lantern-") || available(root) > 32<<20 {
		t.Fatal("expected an explicitly bounded temporary volume")
	}
	b, x := os.MkdirTemp(root, "backup-")
	must(t, x)
	defer os.RemoveAll(b)
	e, x := start(Config{Data: t.TempDir(), Guard: t.TempDir(), Backups: b, Base: "http://127.0.0.1:8844/"}, true)
	must(t, x)
	defer e.close()
	d := publishDocs(t, e, Intent{Target: "new", Single: true}, sample("A", "保留在线"))
	keep, x := e.backup()
	must(t, x)
	content := bytes.Repeat([]byte("synthetic-bounded-storage"), 1<<20)
	h, x := e.saveObject(content)
	must(t, x)
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error {
		s.Dest[d.ID].Pages["A"].Assets = []Asset{{Hash: h, Name: "fixture.txt", Size: int64(len(content)), View: id(), Download: id()}}
		return nil
	}}))
	if _, err := e.backup(); err == nil {
		t.Fatal("oversized backup reported success")
	}
	e.checkPoints()
	if e.maintenance.Valid != keep.At || len(e.maintenance.Points) != 1 {
		t.Fatal("last verified backup lost")
	}
	status(t, e, d.URL, 200, "保留在线", "")
	t.Log("space available", available(root), "bytes, new object", len(content), "bytes; last snapshot and live publication intact")
}
func TestDiskFullAfterWithdrawal(t *testing.T) {
	e := testEngine(t)
	d := publishDocs(t, e, Intent{Target: "new", Single: true}, sample("A", "已确认撤权"))
	status(t, e, d.URL, 200, "已确认撤权", "")
	var count int
	must(t, e.db.QueryRow("PRAGMA page_count").Scan(&count))
	_, x := e.db.Exec("PRAGMA max_page_count=" + strconv.Itoa(count))
	must(t, x)
	// Force new pages during the next pending-state write, not during setup.
	e.hook = func(phase string) {
		if phase == "G" {
			t.Fatal("unexpected write after full volume")
		}
	}
	k, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
	must(t, x)
	status(t, e, d.URL, 404, "", "已确认撤权")
	err := e.write(Change{Action: "withdraw", Stop: k, Apply: func(s *State, n int64) error {
		s.Barriers["A"]++
		removePage(s.Dest[d.ID], "A", n)
		s.Settings.Name = strings.Repeat("X", 1<<20)
		return nil
	}})
	if err == nil {
		t.Fatal("database accepted excess allocation")
	}
	if _, _, err = e.read(); err == nil {
		t.Fatal("served unverifiable state")
	}
	if e.close() == nil {
		t.Fatal("clean marker after failed write")
	}
	if _, x = start(e.Config, false); x == nil {
		t.Fatal("reopened uncertain state")
	}
	if _, x = os.Stat(filepath.Join(e.Guard, "journal.db")); x != nil {
		t.Fatal("evidence absent")
	}

}
