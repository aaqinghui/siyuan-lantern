package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func testEngine(t *testing.T) *Engine {
	t.Helper()
	cfg := Config{Data: t.TempDir(), Guard: t.TempDir(), Backups: t.TempDir(), Base: "http://127.0.0.1:8844/"}
	e, x := start(cfg, true)
	if x != nil {
		t.Fatal(x)
	}
	t.Cleanup(func() {
		if !e.closed {
			e.close()
		}
	})
	return e
}
func noop(*State, int64) error { return nil }
func TestBarrierDoesNotQueueBehindDisk(t *testing.T) {
	for _, point := range []string{"intent", "G", "V", "witness", "P"} {
		t.Run(point, func(t *testing.T) {
			e := testEngine(t)
			entered, resume := make(chan bool), make(chan bool)
			e.hook = func(p string) {
				if p == point {
					close(entered)
					<-resume
				}
			}
			done := make(chan error)
			go func() { done <- e.write(Change{Action: "test", Apply: noop}) }()
			<-entered
			before, _, _ := e.read()
			d := newDest("wiki")
			if _, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, func(*State, int64) error { return denied }); x != denied || !e.allow(before, 0) {
				t.Fatal("unauthorized denial")
			}
			at := time.Now()
			k, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
			if x != nil || time.Since(at) > 250*time.Millisecond {
				t.Fatal("admission blocked")
			}
			after, _, _ := e.read()
			if e.allow(before, 0) || !after.blocked(d, &Page{Doc: Doc{Source: "A"}}) || after.blocked(d, &Page{Doc: Doc{Source: "B"}}) {
				t.Fatal("barrier scope")
			}
			close(resume)
			if x = <-done; x != nil {
				t.Fatal(x)
			}
			after, _, _ = e.read()
			if !after.blocked(d, &Page{Doc: Doc{Source: "A"}}) {
				t.Fatal("later barrier removed")
			}
			e.finishStop(k)
		})
	}
}
func TestRestartRollbackAndLock(t *testing.T) {
	e := testEngine(t)
	if _, err := start(e.Config, false); err == nil {
		t.Fatal("second writer")
	}
	if err := e.close(); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(e.Data, "platform.db")
	old, _ := os.ReadFile(file)
	b, err := start(e.Config, false)
	if err != nil {
		t.Fatal(err)
	}
	if err = b.write(Change{Action: "test", Apply: noop}); err != nil {
		t.Fatal(err)
	}
	if err = b.close(); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(file, old, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = start(e.Config, false); err == nil {
		t.Fatal("accepted rollback")
	}
}
func TestUncleanAndTime(t *testing.T) {
	e := testEngine(t)
	e.clock = func() int64 { return 1 }
	if _, _, x := e.read(); x != locked {
		t.Fatal("clock")
	}
	if e.close() != locked {
		t.Fatal("dirty close")
	}
	if _, err := start(e.Config, false); err == nil {
		t.Fatal("reopened")
	}
}
