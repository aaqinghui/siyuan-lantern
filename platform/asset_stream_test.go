package main

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"
)

type sink struct {
	h              http.Header
	code, n, calls int
	after          func()
}

func (w *sink) Header() http.Header  { return w.h }
func (w *sink) WriteHeader(code int) { w.code = code }
func (w *sink) Write(b []byte) (int, error) {
	if len(b) > 32768 {
		panic("oversized response segment")
	}
	w.n += len(b)
	w.calls++
	if w.calls == 1 && w.after != nil {
		w.after()
	}
	return len(b), nil
}
func streamFixture(t *testing.T) (*Engine, string, string, int) {
	t.Helper()
	e := testEngine(t)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("stream", "合成下载"))
	raw := bytes.Repeat([]byte("abcd"), 4<<20)
	hash, x := e.saveObject(raw)
	must(t, x)
	a := Asset{Name: "sample.txt", View: id(), Download: id(), Hash: hash, Size: int64(len(raw)), Type: "text/plain"}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error { s.Dest[d.ID].Pages["stream"].Assets = []Asset{a}; return nil }}))
	return e, filePath(d, a, "download"), filepath.Join(e.Data, "objects", hash), len(raw)
}
func TestBoundedAssetDownload(t *testing.T) {
	e, url, _, size := streamFixture(t)
	req := httptest.NewRequest("GET", url, nil)
	w := &sink{h: http.Header{}}
	runtime.GC()
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	e.ServeHTTP(w, req)
	runtime.ReadMemStats(&after)
	n := after.TotalAlloc - before.TotalAlloc
	if w.code != 200 || w.n != size || n > 2<<20 {
		t.Fatalf("GET status %d, bytes %d, allocated %d", w.code, w.n, n)
	}
	t.Logf("16 MiB GET allocated %d bytes in %d writes", n, w.calls)
	for _, c := range []struct {
		method, header string
		code           int
		body           string
	}{
		{"HEAD", "", 200, ""}, {"HEAD", "bytes=80-85", 206, ""}, {"GET", "bytes=32766-32770", 206, "cdabc"}, {"GET", "bytes=-5", 206, "dabcd"},
		{"GET", "bytes=16777214-", 206, "cd"}, {"GET", "bytes=16777216-", 416, ""}, {"GET", "bytes=1-0", 416, ""}, {"GET", "bytes=1-2,4-6", 416, ""}, {"GET", "bytes=-0", 416, ""},
	} {
		req := httptest.NewRequest(c.method, url, nil)
		req.Header.Set("Range", c.header)
		code := httptest.NewRecorder()
		e.ServeHTTP(code, req)
		if code.Code != c.code || c.code < 400 && code.Body.String() != c.body {
			t.Fatal("range mismatch", c.method, c.header, code.Code)
		}
	}
}
func TestChangedOrRevokedAssetStops(t *testing.T) {
	e, url, path, size := streamFixture(t)
	w := &sink{h: http.Header{}, after: func() {
		f, x := os.OpenFile(path, os.O_WRONLY, 0600)
		must(t, x)
		defer f.Close()
		_, x = f.WriteAt([]byte("X"), 32768)
		must(t, x)
	}}
	e.ServeHTTP(w, httptest.NewRequest("GET", url, nil))
	if w.n != 32768 {
		t.Fatalf("corrupt segment released or input retained in memory, bytes %d/%d", w.n, size)
	}
	req := httptest.NewRequest("GET", url, nil)
	req.Header.Set("Range", "bytes=0-1")
	blocked := httptest.NewRecorder()
	e.ServeHTTP(blocked, req)
	if blocked.Code != 404 || blocked.Header().Get("Content-Disposition") != "" {
		t.Fatal("partially corrupt source exposed")
	}
}
func TestConcurrentAssetBackupAndRevocation(t *testing.T) {
	e, url, _, _ := streamFixture(t)
	p := author(e)
	done, started := make(chan struct{}), make(chan struct{}, 2)
	streams := make(chan int, 2)
	for i := 0; i < 2; i++ {
		go func() {
			w := &sink{h: http.Header{}, after: func() { started <- struct{}{}; <-done }}
			e.ServeHTTP(w, httptest.NewRequest("GET", url, nil))
			streams <- w.n
		}()
	}
	for i := 0; i < 2; i++ {
		select {
		case <-started:
		case <-time.After(10 * time.Second):
			close(done)
			t.Fatal("blocked before first chunk")
		}
	}
	b, x := e.backup()
	must(t, x)
	if len(b.Objects) == 0 {
		t.Fatal("attachment missing in backup")
	}
	sendAction(t, e, p, Request{Action: "withdraw", Source: "stream", Terminate: true})
	close(done)
	for i := 0; i < 2; i++ {
		if <-streams != 32768 {
			t.Fatal("continued after revocation")
		}
	}
	rr := httptest.NewRecorder()
	e.ServeHTTP(rr, httptest.NewRequest("GET", url, nil))
	if rr.Code != 404 {
		t.Fatal("revoked address visible")
	}
	_, x = io.Copy(io.Discard, rr.Result().Body)
	must(t, x)
}
