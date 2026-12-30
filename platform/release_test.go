package main

import (
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestSmallProfileAndCheckpoint(t *testing.T) {
	cfg := Config{Data: t.TempDir(), Guard: t.TempDir(), Backups: t.TempDir(), Base: "http://127.0.0.1:8844/", Small: true}
	e, x := start(cfg, true)
	must(t, x)
	t.Cleanup(func() {
		if !e.closed {
			e.close()
		}
	})
	if cap(e.auth.readers) != 1 || cap(e.auth.authors) != 1 || cap(e.auth.waiting) != 2 || cap(e.searches) != 2 || e.projection.limit != 24<<20 {
		t.Fatal("small resource limits")
	}
	first, x := e.auth.admitPassword(true)
	must(t, x)
	if _, err := e.auth.admitPassword(true); err == nil {
		t.Fatal("second author accepted")
	}
	first()
	test := func(want int) {
		t.Helper()
		w := httptest.NewRecorder()
		e.ServeHTTP(w, httptest.NewRequest("GET", cfg.Base+"readyz", nil))
		if w.Code != want || want == 200 && (w.Header().Get("X-Lantern-Contract") != publicationContract || w.Body.String() != "ready") {
			t.Fatalf("readiness %d, expected %d", w.Code, want)
		}
	}
	test(503)
	digest, x := e.auth.password(id(), "", true)
	must(t, x)
	if len(digest) != 96 || e.auth.trimAt.Load() <= time.Now().UnixNano() {
		t.Fatal("password or trim scheduling changed")
	}
	must(t, e.write(Change{Action: "test", Apply: func(s *State, n int64) error { s.Auth.Login = digest; s.Settings.Keep = 1; return nil }}))
	test(200)
	e.maintenance.Checking = true
	test(503)
	e.maintenance.Checking = false
	e.maintenance.Error = "invalid backup"
	test(503)
	e.maintenance.Error = ""
	before, x := e.backup()
	must(t, x)
	must(t, e.checkpoint())
	must(t, inspectEvidence(cfg))
	files, x := filepath.Glob(filepath.Join(cfg.Backups, "*.lamp"))
	must(t, x)
	if len(files) != 2 {
		t.Fatal("checkpoint rotated prior backup")
	}
	must(t, os.WriteFile(filepath.Join(cfg.Backups, before.ID+".lamp"), []byte("damaged"), 0600))
	other, x := start(cfg, false)
	must(t, x)
	if other.checkpoint() == nil {
		t.Fatal("corrupt recovery point ignored")
	}
	must(t, inspectEvidence(cfg))
}

func TestSmallDoesNotWarmOrKeepCorpus(t *testing.T) {
	e := testEngine(t)
	e.Small = true
	page := &Page{Body: "missing"}
	if !e.searchData(newDest("wiki"), page).Failed {
		t.Fatal("missing body accepted")
	}
	if _, ok := e.corpus.Load(page.Body); ok {
		t.Fatal("search retained failed entry")
	}
}
