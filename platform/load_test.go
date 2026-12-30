package main

import (
	"fmt"
	"os"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// Run with LANTERN_SAMPLE_SECONDS set. No external traffic or real notes.
func TestReaderLoad(t *testing.T) {
	seconds, _ := strconv.Atoi(os.Getenv("LANTERN_SAMPLE_SECONDS"))
	if seconds < 1 {
		t.Skip("explicit load sample only")
	}
	e := testEngine(t)
	n := nowMS()
	d := newDest("wiki")
	d.URL = e.Base + "guide/"
	d.Status = "live"
	d.Name = "合成压测"
	const count = 8000
	typical := strings.Repeat("测试文字 Mixed42 短词 青禾。", 650)
	for i := 0; i < count; i++ {
		src := fmt.Sprintf("test%d", i)
		raw := []byte(typical + src)
		body := sum(raw)
		x := os.WriteFile(e.Data+"/objects/"+body, raw, 0600)
		must(t, x)
		a := &Page{Doc: Doc{Source: src, Title: src, Alias: src, Body: body, Order: i}, Access: id(), Approved: true, Version: 1, First: n}
		d.Pages[src] = a
	}
	others := []*Destination{}
	for i := 0; i < 209; i++ {
		kind := "share"
		if i < 9 {
			kind = "blog"
		}
		dst := newDest(kind)
		dst.URL = e.Base + "u-" + strconv.Itoa(i) + "/"
		dst.Status = "live"
		for j := 0; j < 9; j++ {
			src := "test" + strconv.Itoa(j)
			a := *d.Pages[src]
			a.Access = id()
			dst.Pages[src] = &a
		}
		others = append(others, dst)
	}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error {
		s.Dest[d.ID] = d
		for _, other := range others {
			s.Dest[other.ID] = other
		}
		return nil
	}}))
	if os.Getenv("LANTERN_PREWARM") == "1" {
		for _, p := range d.Pages {
			e.searchData(d, p)
		}
	}
	t.Log("fixture ready", runtime.Version(), count, len(typical), len(others)+1)
	var mu sync.Mutex
	samples := map[string][]int64{}
	record := func(kind string, ts time.Time) {
		mu.Lock()
		samples[kind] = append(samples[kind], time.Since(ts).Microseconds())
		mu.Unlock()
	}
	var bad, skipped atomic.Int64
	var wg sync.WaitGroup
	workers := make(chan struct{}, 20)
	warm, _ := strconv.Atoi(os.Getenv("LANTERN_WARM_SECONDS"))
	start := time.Now()
	until := start.Add(time.Duration(seconds+warm) * time.Second)
	measure := start.Add(time.Duration(warm) * time.Second)
	tick := time.NewTicker(time.Second / 13)
	defer tick.Stop()
	for i := 0; time.Now().Before(until); i++ {
		<-tick.C
		select {
		case workers <- struct{}{}:
		default:
			skipped.Add(1)
			continue
		}
		wg.Add(1)
		go func(j int) {
			defer wg.Done()
			defer func() { <-workers }()
			k := "page"
			u := d.pageURL(d.Pages["test"+strconv.Itoa(j%count)])
			marker := "Mixed42"
			if j%13 < 3 {
				k = []string{"high", "zero", "mixed"}[j%13]
				u = d.URL + "search?q=" + []string{"青禾", "暮雪", "青禾+Mixed42"}[j%13]
				marker = "8000 篇结果"
				if k == "zero" {
					marker = "0 篇结果"
				}
			}
			ts := time.Now()
			code, b := visit(e, u)
			if code != 200 || !strings.Contains(b, marker) {
				bad.Add(1)
			}
			if ts.After(measure) {
				record(k, ts)
			}
		}(i)
	}
	wg.Wait()
	for k, vs := range samples {
		slices.Sort(vs)
		t.Logf("%s n=%d p95=%d p99=%d max=%d us", k, len(vs), vs[(len(vs)-1)*95/100], vs[(len(vs)-1)*99/100], vs[len(vs)-1])
	}
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	t.Logf("wrong=%d saturated=%d heapSysMiB=%d", bad.Load(), skipped.Load(), m.HeapSys>>20)
	if bad.Load() > 0 || skipped.Load() > 0 {
		t.Fail()
	}
}
