package main

import (
	"net/http"
	"net/http/httptest"
	"os"
	"runtime"
	"strings"
	"sync"
	"testing"
)

// Exercise the normal article route, not the separate /file/download handler.
func TestBoundedArticleChecksUnderFourReaders(t *testing.T) {
	e, file, path, _ := streamFixture(t)
	v, _, x := e.read()
	must(t, x)
	var pageURL string
	for _, d := range v.S.Dest {
		if p := d.Pages["stream"]; p != nil {
			pageURL = d.pageURL(p)
		}
	}
	if pageURL == "" || strings.Contains(pageURL, "/file/") {
		t.Fatal("missing synthetic article")
	}
	const readers = 4
	var results [readers]*httptest.ResponseRecorder
	start := make(chan struct{})
	var group sync.WaitGroup
	for i := 0; i < readers; i++ {
		group.Add(1)
		go func(i int) {
			defer group.Done()
			results[i] = httptest.NewRecorder()
			<-start
			e.ServeHTTP(results[i], httptest.NewRequest("GET", pageURL, nil))
		}(i)
	}
	runtime.GC()
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	close(start)
	group.Wait()
	runtime.ReadMemStats(&after)
	for i, w := range results {
		if w.Code != 200 || !strings.Contains(w.Body.String(), "合成下载") {
			t.Fatalf("reader %d rejected: %d", i, w.Code)
		}
	}
	n := after.TotalAlloc - before.TotalAlloc
	t.Logf("four concurrent article reads, each with 16 MiB asset: %d bytes allocated", n)
	if n > 8<<20 {
		t.Errorf("page validation allocated %d bytes", n)
	}
	f, x := os.OpenFile(path, os.O_WRONLY, 0600)
	must(t, x)
	_, x = f.WriteAt([]byte("x"), 15<<20)
	must(t, x)
	must(t, f.Close())
	for _, url := range []string{pageURL, file} {
		for _, method := range []string{"GET", "HEAD"} {
			w := httptest.NewRecorder()
			e.ServeHTTP(w, httptest.NewRequest(method, url, nil))
			if w.Code != 404 || strings.Contains(w.Body.String(), "合成下载") {
				t.Fatal("corrupt object still visible")
			}
		}
	}
}

func TestMaintenanceProbeCannotCollideWithSite(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "maintenance-probe")
	for _, address := range []string{d.URL, strings.TrimSuffix(d.URL, "/")} {
		w := httptest.NewRecorder()
		e.ServeHTTP(w, httptest.NewRequest("GET", address, nil))
		if w.Code != 200 {
			t.Fatalf("legacy site changed: %d", w.Code)
		}
	}
	if _, err := canonical(e.Base + "static"); err == nil {
		t.Fatal("probe prefix must be reserved")
	}
	if _, err := canonical(e.Base + "readyz"); err == nil {
		t.Fatal("readiness route still offered to new sites")
	}
	w := httptest.NewRecorder()
	e.ServeHTTP(w, httptest.NewRequest(http.MethodGet, e.Base+"static/lantern-maintenance-probe", nil))
	if w.Code != 404 {
		t.Fatal("probe resolved to content")
	}
}
