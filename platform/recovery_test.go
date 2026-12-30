package main

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func TestProcessStops(t *testing.T) {
	if point := os.Getenv("LANTERN_TEST_CUT"); point != "" {
		tmp := os.Getenv("LANTERN_TEST_DIR")
		cfg := Config{Data: tmp + "/data", Guard: tmp + "/guard", Backups: tmp + "/backups", Base: "http://127.0.0.1:8844/"}
		e, x := start(cfg, true)
		must(t, x)
		e.hook = func(s string) {
			if s == point {
				os.Exit(87)
			}
		}
		if point == "R" {
			_, x = e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
			must(t, x)
			os.Exit(87)
		}
		if x = e.write(Change{Action: "test", Apply: noop}); x != nil {
			t.Fatal(x)
		}
		if point == "H" {
			os.Exit(87)
		}
		t.Fatal("cut missed")
	}
	for _, phase := range []string{"R", "intent", "G", "V", "witness", "P", "H"} {
		t.Run(phase, func(t *testing.T) {
			tmp := t.TempDir()
			cmd := exec.Command(os.Args[0], "-test.run=^TestProcessStops$")
			cmd.Env = append(os.Environ(), "LANTERN_TEST_CUT="+phase, "LANTERN_TEST_DIR="+tmp)
			if code, ok := cmd.Run().(*exec.ExitError); !ok || code.ExitCode() != 87 {
				t.Fatal("test child did not hit selected crash phase")
			}
			cfg := Config{Data: tmp + "/data", Guard: tmp + "/guard", Backups: tmp + "/backups", Base: "http://127.0.0.1:8844/"}
			if _, x := start(cfg, false); x == nil {
				t.Fatal("reopened dirty generation")
			}
			guard, x := openDB(filepath.Join(cfg.Guard, "journal.db"))
			must(t, x)
			defer guard.Close()
			var count int
			must(t, guard.QueryRow("select count(*) from decisions where seq=1").Scan(&count))
			if (phase == "P" || phase == "H") != (count == 1) {
				t.Fatal("inconsistent commit evidence")
			}
		})
	}
}

type pauseWriter struct {
	*httptest.ResponseRecorder
	entered, proceed chan struct{}
	calls            int
}

func (w *pauseWriter) Write(b []byte) (int, error) {
	n, x := w.ResponseRecorder.Write(b)
	w.calls++
	if w.calls == 1 {
		close(w.entered)
		<-w.proceed
	}
	return n, x
}
func TestStopStreamAtNextSegment(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	raw := bytes.Repeat([]byte("synthetic"), 120000)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "第一篇"), sample("B", "独立"))
	h, x := e.saveObject(raw)
	must(t, x)
	a := Asset{Name: "test.txt", View: id(), Download: id(), Hash: h, Type: "text/plain", Size: int64(len(raw))}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error { s.Dest[d.ID].Pages["A"].Assets = []Asset{a}; return nil }}))
	w := &pauseWriter{ResponseRecorder: httptest.NewRecorder(), entered: make(chan struct{}), proceed: make(chan struct{})}
	done := make(chan bool)
	go func() {
		e.ServeHTTP(w, httptest.NewRequest(http.MethodGet, filePath(d, a, "download"), nil))
		close(done)
	}()
	select {
	case <-w.entered:
	case <-time.After(time.Second * 5):
		t.Fatal("no segment")
	}
	sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Terminate: true})
	status(t, e, d.pageURL(d.Pages["B"]), 200, "独立", "第一篇")
	close(w.proceed)
	<-done
	if w.calls != 1 || w.Body.Len() != 32768 {
		t.Fatal("continued old stream")
	}
}
func TestBackupWholeWindow(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "data")
	const total = 100
	docs := make([]Material, total)
	for j := range docs {
		docs[j] = sample("T"+id()[:12], "合成数据 "+id())
	}
	d = publishDocs(t, e, Intent{Target: d.ID}, docs...)
	h, x := e.saveObject(bytes.Repeat([]byte("isolation"), 1<<20))
	must(t, x)
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error {
		s.Settings.Keep = 2
		s.Dest[d.ID].Pages[docs[0].Source].Assets = []Asset{{Name: "合成附件", Hash: h, Download: id(), Size: 9 << 20}}
		return nil
	}}))
	started := time.Now()
	var last *Bundle
	done := make(chan struct{})
	count := make(chan int)
	go func() {
		n := 0
		for {
			select {
			case <-done:
				count <- n
				return
			default:
				code, _ := visit(e, d.pageURL(d.Pages[docs[1].Source]))
				if code == 200 {
					n++
				}
				time.Sleep(time.Millisecond)
			}
		}
	}()
	for i := 0; i < 3; i++ {
		last, x = e.backup()
		must(t, x)
	}
	if len(e.maintenance.Points) != 2 {
		t.Fatal("rotation")
	}
	p := author(e)
	plan, x := e.maintain(p, Request{Action: "drill", Target: d.ID, Backup: last.ID})
	must(t, x)
	_, x = e.maintain(p, Request{Action: "restore", ID: id(), Target: d.ID, Backup: last.ID, Confirm: plan.(M)["Plan"].(string), Revision: state(e).Seq, Terminate: true})
	must(t, x)
	close(done)
	visits := <-count
	if visits == 0 {
		t.Fatal("no background reads")
	}
	selected := []string{}
	for _, m := range docs {
		selected = append(selected, m.Source)
	}
	restored := change(t, e, d, Request{Action: "activate", Selected: selected})
	a := restored.Pages[docs[0].Source].Assets[0]
	w := httptest.NewRecorder()
	e.ServeHTTP(w, httptest.NewRequest(http.MethodGet, filePath(restored, a, "download"), nil))
	data, x := io.ReadAll(w.Result().Body)
	must(t, x)
	if w.Code != 200 || sum(data) != h {
		t.Fatal("wrong recovered payload")
	}
	t.Logf("100 pages, 9 MiB attachment, three snapshots, rotation, drill, preflight backup, restore, reopen and file check: %v, %d concurrent reads", time.Since(started), visits)
}
