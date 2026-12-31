package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func claimedOriginal(t *testing.T) (*Engine, Config) {
	t.Helper()
	c := noBackupConfig(t)
	e, err := start(c, true)
	must(t, err)
	t.Cleanup(func() {
		if !e.closed {
			e.release()
		}
	})
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error { s.Auth.Login = "synthetic"; return nil }}))
	return e, c
}

func switchReady(t *testing.T, e *Engine, expected int, admission string) {
	t.Helper()
	w := httptest.NewRecorder()
	e.ServeHTTP(w, httptest.NewRequest("GET", e.Base+"readyz", nil))
	if w.Code != expected || w.Header().Get("X-Lantern-Admission") != admission {
		t.Fatalf("ready %d, admission %q", w.Code, w.Header().Get("X-Lantern-Admission"))
	}
}

func syntheticReader(t *testing.T, e *Engine, link, password string) *http.Cookie {
	t.Helper()
	r := httptest.NewRequest("POST", link, strings.NewReader("password="+password))
	r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
	w := httptest.NewRecorder()
	e.ServeHTTP(w, r)
	if w.Code != 303 || len(w.Result().Cookies()) == 0 {
		t.Fatalf("reader login %d", w.Code)
	}
	return w.Result().Cookies()[0]
}

func TestOriginalDrainWithdrawalAndSessions(t *testing.T) {
	e, c := claimedOriginal(t)
	pw := id()
	d := publishDocs(t, e, Intent{Target: "new", Password: pw, Duration: 3600000}, sample("A", "revoked-A"), sample("B", "retained-B"))
	other := publishDocs(t, e, Intent{Target: "new"}, sample("C", "revoked-C"))
	raw := bytes.Repeat([]byte("synthetic-segment-"), 32768)
	hash, err := e.saveObject(raw)
	must(t, err)
	file := Asset{Name: "revoked.txt", View: id(), Download: id(), Hash: hash, Size: int64(len(raw)), Type: "text/plain"}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error { s.Dest[d.ID].Pages["A"].Assets = []Asset{file}; return nil }}))
	oldCookie := syntheticReader(t, e, d.URL, pw)
	link := filePath(d, file, "download")
	a, b := d.pageURL(d.Pages["A"]), d.pageURL(d.Pages["B"])
	get := func(service *Engine, url string, cookie *http.Cookie, method string, partial bool) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, url, nil)
		if cookie != nil {
			r.AddCookie(cookie)
		}
		if partial {
			r.Header.Set("Range", "bytes=1-8")
		}
		w := httptest.NewRecorder()
		service.ServeHTTP(w, r)
		return w
	}
	if w := get(e, link, oldCookie, "GET", true); w.Code != 206 || !bytes.Equal(w.Body.Bytes(), raw[1:9]) {
		t.Fatal("valid range refused")
	}
	v, err := verifyVolumes(c, true)
	must(t, err)
	p := author(e)
	admin := httptest.NewRecorder()
	e.auth.issue(admin, state(e), "author", p.Generation, nowMS())
	cookie := admin.Result().Cookies()[0]
	snapshot := func(svc *Engine) int {
		r := httptest.NewRequest("POST", c.Base+"api/v1/admin/action", bytes.NewReader(encode(Request{ID: id(), Action: "snapshot"})))
		r.Header.Set("X-Lantern", "1")
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Origin", strings.TrimSuffix(c.Base, "/"))
		r.AddCookie(cookie)
		w := httptest.NewRecorder()
		svc.ServeHTTP(w, r)
		return w.Code
	}
	if snapshot(e) != 200 {
		t.Fatal("synthetic author session unavailable")
	}
	w := &pauseWriter{ResponseRecorder: httptest.NewRecorder(), entered: make(chan struct{}), proceed: make(chan struct{})}
	req := httptest.NewRequest("GET", link, nil)
	req.AddCookie(oldCookie)
	finish := make(chan struct{})
	go func() { defer close(finish); e.ServeHTTP(w, req) }()
	select {
	case <-w.entered:
	case <-time.After(3 * time.Second):
		t.Fatal("asset did not start")
	}
	switchReady(t, e, 200, "open")
	e.writer.Lock()
	held := true
	released := false
	defer func() {
		if held {
			e.writer.Unlock()
		}
		if !released {
			close(w.proceed)
		}
	}()
	ids := map[string]string{"A": id(), "C": id()}
	done := make(chan error, 2)
	for src, op := range ids {
		go func(src, op string) {
			_, x := e.command(p, Request{Action: "withdraw", ID: op, Source: src, Terminate: true})
			done <- x
		}(src, op)
	}
	deadline := time.Now().Add(2 * time.Second)
	for {
		current, _, err := e.read()
		must(t, err)
		if current.blocked(d, d.Pages["A"]) && current.blocked(other, other.Pages["C"]) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("missing accepted restriction")
		}
		time.Sleep(time.Millisecond)
	}
	gate := filepath.Join(c.Gate, "maintenance")
	must(t, os.WriteFile(gate, []byte("maintenance"), 0644))
	switchReady(t, e, 503, "")
	if e.close() == nil || e.closed {
		t.Fatal("writer closed before drain")
	}
	if _, err = e.command(p, Request{Action: "withdraw", ID: id(), Source: "B", Terminate: true}); err != locked {
		t.Fatal("new restriction admitted after closure")
	}
	close(w.proceed)
	released = true
	select {
	case <-finish:
	case <-time.After(3 * time.Second):
		t.Fatal("stream did not drain")
	}
	if w.Body.Len() != 32768 {
		t.Fatalf("emitted %d bytes past admission", w.Body.Len())
	}
	e.writer.Unlock()
	held = false
	for range ids {
		select {
		case err := <-done:
			must(t, err)
		case <-time.After(3 * time.Second):
			t.Fatal("accepted withdrawal did not finish")
		}
	}
	current, _, err := e.read()
	must(t, err)
	if len(current.Stops) != 0 || current.S.Dest[d.ID].Pages["B"] == nil {
		t.Fatal("orphan barrier or unrelated withdrawal")
	}
	for src, op := range ids {
		result := current.S.Ops[key(p.ID, op)]
		if result == nil || result.State != "done" || result.Checked == 0 || current.S.Barriers[src] < 1 {
			t.Fatal("withdrawal not durably verified")
		}
	}
	switchReady(t, e, 200, "closed")
	if get(e, b, oldCookie, "GET", false).Code != 503 || snapshot(e) != 503 {
		t.Fatal("closed maintenance admitted business request")
	}
	proof, err := verifyVolumesAt(c, true, v.Sequence)
	must(t, err)
	if proof.Sequence <= v.Sequence || proof.Anchor.Hash != v.Commit || proof.Anchor.Sequence != v.Sequence {
		t.Fatal("lost witness")
	}
	must(t, e.close())
	stopped, err := verifyVolumesAt(c, false, v.Sequence)
	must(t, err)
	if !bytes.Equal(encode(proof), encode(stopped)) {
		t.Fatal("changed commit while stopped")
	}
	next, err := start(c, false)
	must(t, err)
	defer func() {
		if !next.closed {
			next.release()
		}
	}()
	switchReady(t, next, 200, "closed")
	must(t, os.Remove(gate))
	switchReady(t, next, 200, "open")
	if snapshot(next) == 200 || strings.Contains(get(next, b, oldCookie, "GET", false).Body.String(), "retained-B") {
		t.Fatal("old session survived switch")
	}
	fresh := syntheticReader(t, next, d.URL, pw)
	if !strings.Contains(get(next, b, fresh, "GET", false).Body.String(), "retained-B") {
		t.Fatal("unrelated article inaccessible")
	}
	for _, token := range []*http.Cookie{oldCookie, nil, fresh} {
		for _, address := range []string{a, link, filePath(d, file, "view")} {
			for _, method := range []string{"GET", "HEAD"} {
				r := get(next, address, token, method, true)
				if r.Code == 206 || r.Code == 200 || strings.Contains(r.Body.String(), "revoked-A") || bytes.Contains(r.Body.Bytes(), raw[1:9]) {
					t.Fatalf("revoked content accessible via %s (%d)", method, r.Code)
				}
			}
		}
	}
	must(t, next.close())
	absentBackup(t, c)
	t.Log("two accepted withdrawals drained; old sessions blocked; one 32 KiB segment sent; retained article reachable after fresh login")
}

func TestDecisionWitnessReadsTheExactOriginalPosition(t *testing.T) {
	e, c := claimedOriginal(t)
	seen, err := verifyVolumes(c, true)
	must(t, err)
	for i := 0; i < 3; i++ {
		must(t, e.write(Change{Action: "advance", Apply: noop}))
	}
	row, err := verifyVolumesAt(c, true, seen.Sequence)
	must(t, err)
	if row.Anchor.Sequence != seen.Sequence || row.Anchor.Hash != seen.Commit || row.Commit == seen.Commit {
		t.Fatal("earlier decision omitted or replaced with head")
	}
	var raw []byte
	var d decision
	must(t, e.guard.QueryRow("SELECT data FROM decisions WHERE seq=?", seen.Sequence).Scan(&raw))
	must(t, json.Unmarshal(raw, &d))
	d.Hash = strings.Repeat("9", 64)
	_, err = e.guard.Exec("UPDATE decisions SET data=? WHERE seq=?", encode(d), seen.Sequence)
	must(t, err)
	fork, err := verifyVolumesAt(c, true, seen.Sequence)
	must(t, err)
	if fork.Commit != row.Commit || fork.Sequence != row.Sequence || fork.Anchor.Hash != d.Hash || fork.Anchor.Hash == seen.Commit {
		t.Fatal("prior-position contradiction hidden")
	}
	_, err = e.guard.Exec("UPDATE decisions SET data=? WHERE seq=?", raw, seen.Sequence)
	must(t, err)
	must(t, e.close())
	before := volumeContent(t, c)
	good, err := verifyVolumesAt(c, false, seen.Sequence)
	must(t, err)
	if good.Anchor.Hash != seen.Commit || !bytes.Equal(encode(before), encode(volumeContent(t, c))) {
		t.Fatal("stopped reader changed original files")
	}
	lower, err := verifyVolumesAt(c, false, good.Sequence+1)
	must(t, err)
	if lower.Anchor.Hash != "" || lower.Sequence >= lower.Anchor.Sequence {
		t.Fatal("rewind cannot be detected")
	}
}

func TestOriginalRejectsPendingSwitchAndClockAnomalies(t *testing.T) {
	for _, which := range []string{"marker", "pending", "withdrawal", "clock", "floor"} {
		t.Run(which, func(t *testing.T) {
			e, c := claimedOriginal(t)
			must(t, os.WriteFile(filepath.Join(c.Gate, "maintenance"), []byte("maintenance"), 0644))
			switch which {
			case "marker":
				_, x := e.guard.Exec("UPDATE marker SET stage='decide'")
				must(t, x)
			case "pending":
				_, x := e.db.Exec("INSERT INTO pending VALUES(1,?)", []byte("{}"))
				must(t, x)
			case "withdrawal":
				must(t, os.Remove(filepath.Join(c.Gate, "maintenance")))
				must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error {
					s.Ops["queued"] = &Operation{Action: "withdraw", State: "checking"}
					return nil
				}}))
				must(t, os.WriteFile(filepath.Join(c.Gate, "maintenance"), []byte("maintenance"), 0644))
			case "clock":
				at := e.lower - 1
				e.clock = func() int64 { return at }
			case "floor":
				future := nowMS() + 3600000
				e.clock = func() int64 { return future }
				must(t, e.close())
				if _, err := verifyVolumes(c, false); err == nil {
					t.Fatal("future floor accepted")
				}
				if _, err := start(c, false); err == nil {
					t.Fatal("clock behind floor was ignored")
				}
				return
			}
			switchReady(t, e, 503, "")
			if e.close() == nil {
				t.Fatal("closed with unresolved work")
			}
			if _, err := verifyVolumes(c, false); err == nil {
				t.Fatal("unresolved work reported as clean")
			}
		})
	}
}

func TestUndrainedAdmissionWithoutAnActiveWriter(t *testing.T) {
	e, c := claimedOriginal(t)
	op := id()
	token, err := e.stop(Barrier{Kind: "withdraw", Source: "held", Operation: op}, noop)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(c.Gate, "maintenance"), []byte("maintenance"), 0644))
	switchReady(t, e, 503, "")
	if err = e.close(); err != locked || e.closed {
		t.Fatal("closed before the admitted command reached the writer")
	}
	for _, change := range []Change{
		{Action: "fixture", Apply: noop},
		{Action: "withdraw", Op: id(), Stop: token, Apply: noop},
		{Action: "withdraw", Op: op, Stop: id(), Apply: noop},
		{Action: "verify", Op: op, finishWithdrawal: true, Apply: noop},
	} {
		if e.write(change) != locked {
			t.Fatal("unrelated write crossed the gate")
		}
	}
	switchReady(t, e, 503, "")
	if err = e.write(Change{Action: "withdraw", Op: op, Stop: token, Apply: func(*State, int64) error { return denied }}); err != denied {
		t.Fatal("admission bypassed the normal permission check")
	}
	switchReady(t, e, 200, "closed")
	if e.write(Change{Action: "withdraw", Op: op, Stop: token, Apply: noop}) != locked {
		t.Fatal("spent admission replayed")
	}
	must(t, e.close())
}
