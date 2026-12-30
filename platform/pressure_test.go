package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// 100 new, independent, authorized withdrawals. Each starts with a new source
// in 10 sites and 200 shares. Unlike a retry, every source is readable first.
func TestFreshWithdrawals(t *testing.T) {
	if os.Getenv("LANTERN_WITHDRAWALS") != "yes" {
		t.Skip("explicit pressure sample only")
	}
	var full, accepted, durable, replay, query []int64
	var maxWAL, maxHeap uint64
	secret := id()
	for j := 0; j < 100; j++ {
		e := testEngine(t)
		p := author(e)
		source := id()
		hash, x := e.saveObject([]byte("标记青禾"))
		must(t, x)
		independent, x := e.saveObject([]byte("无关暮雪"))
		must(t, x)
		password, x := e.auth.password(secret, "", true)
		must(t, x)
		dests := []*Destination{}
		for k := 0; k < 210; k++ {
			kind := "share"
			if k < 10 {
				kind = "wiki"
			}
			d := newDest(kind)
			d.URL = e.Base + "s/" + id() + "/"
			if k < 10 {
				d.URL = e.Base + "site" + strconv.Itoa(k) + "/"
			}
			d.Status = "live"
			d.Name = "demo"
			d.Pages[source] = &Page{Doc: Doc{Source: source, Body: hash, Title: "甲", Alias: "a"}, Access: id(), Approved: true}
			d.Pages["other"] = &Page{Doc: Doc{Source: "other", Body: independent, Title: "乙", Alias: "b"}, Access: id(), Approved: true}
			dests = append(dests, d)
		}
		must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error {
			s.Auth.Login = password
			for _, d := range dests {
				s.Dest[d.ID] = d
			}
			return nil
		}}))
		for _, d := range dests {
			status(t, e, d.pageURL(d.Pages[source]), 200, "青禾", "")
			status(t, e, d.pageURL(d.Pages["other"]), 200, "暮雪", "")
		}
		cookie := httptest.NewRecorder()
		e.auth.issue(cookie, state(e), "author", p.Generation, nowMS())
		var receipt M
		fire := func(msg Request) {
			request := httptest.NewRequest(http.MethodPost, e.Base+"api/v1/admin/action", bytes.NewReader(encode(msg)))
			request.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
			request.Header.Set("X-Lantern", "1")
			request.AddCookie(cookie.Result().Cookies()[0])
			w := httptest.NewRecorder()
			e.ServeHTTP(w, request)
			if w.Code != 200 {
				t.Fatal("withdraw HTTP", w.Code)
			}
			data, _ := io.ReadAll(w.Result().Body)
			must(t, json.Unmarshal(data, &receipt))
		}
		r := Request{ID: id(), Action: "withdraw", Source: source, Terminate: true, Reauth: secret}
		var atP int64
		e.hook = func(phase string) {
			if phase == "P" && atP == 0 {
				atP = nowMS()
			}
		}
		start := nowMS()
		fire(r)
		if receipt["State"] != "done" || len(receipt["Effects"].([]any)) != 210 {
			t.Fatal("not fully verified")
		}
		accepted = append(accepted, int64(receipt["Accepted"].(float64))-start)
		durable = append(durable, atP-start)
		full = append(full, nowMS()-start)
		for _, d := range dests {
			status(t, e, d.pageURL(d.Pages[source]), 404, "", "青禾")
			status(t, e, d.pageURL(d.Pages["other"]), 200, "暮雪", "青禾")
		}
		start = nowMS()
		fire(r)
		replay = append(replay, nowMS()-start)
		start = nowMS()
		fire(Request{Action: "query", ID: r.ID})
		query = append(query, nowMS()-start)
		f, _ := os.Stat(e.Data + "/platform.db-wal")
		if f != nil {
			maxWAL = max(maxWAL, uint64(f.Size()))
		}
		var mem runtime.MemStats
		runtime.ReadMemStats(&mem)
		maxHeap = max(maxHeap, mem.HeapSys)
		must(t, e.close())
	}
	for k, group := range map[string][]int64{"A0-R": accepted, "A0-P": durable, "A0-K-response": full, "same-request": replay, "query": query} {
		slices.Sort(group)
		t.Logf("%s n=%d p95=%d p99=%d max=%d ms", k, len(group), group[94], group[98], group[99])
	}
	t.Log("verified 84,000 visits, max WAL bytes", maxWAL, "peak heap reserved", maxHeap)
}
