package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type mixedMetrics struct {
	sync.Mutex
	latency                          map[string][]int64
	failures                         map[string]int
	limited, completed, mediaClosed  atomic.Int64
	maxHeap, maxWAL, maxBackup       uint64
	maxGuard, maxData, backupWorking uint64
}

func (m *mixedMetrics) record(k string, us int64, ok bool) {
	m.Lock()
	defer m.Unlock()
	if !ok {
		m.failures[k]++
	}
	m.latency[k] = append(m.latency[k], us)
}
func (m *mixedMetrics) print(t *testing.T) {
	m.Lock()
	defer m.Unlock()
	for k, values := range m.latency {
		slices.Sort(values)
		pct := func(f float64) float64 { return float64(values[int(math.Ceil(f*float64(len(values))))-1]) / 1000 }
		t.Logf("%s n=%d p95=%.2f p99=%.2f max=%.2f ms errors=%d", k, len(values), pct(.95), pct(.99), pct(1), m.failures[k])
	}
	t.Logf("completed=%d throttled=%d truncated=%d peakHeapSys=%d maxWAL=%d maxBackup=%d bytes", m.completed.Load(), m.limited.Load(), m.mediaClosed.Load(), m.maxHeap, m.maxWAL, m.maxBackup)
	t.Logf("sampledBytes: dbAndWAL=%d guard=%d backupIncludingUnverified=%d", m.maxData, m.maxGuard, m.backupWorking)
	if len(m.failures) > 0 {
		t.Errorf("errors=%v", m.failures)
	}
}

type slowMedia struct {
	h       http.Header
	written int
	code    int
}

func (w *slowMedia) Header() http.Header  { return w.h }
func (w *slowMedia) WriteHeader(code int) { w.code = code }
func (w *slowMedia) Write(b []byte) (int, error) {
	time.Sleep(8 * time.Millisecond)
	w.written += len(b)
	return len(b), nil
}

func TestMixedWindow(t *testing.T) {
	seconds, _ := strconv.Atoi(os.Getenv("LANTERN_MIXED_SECONDS"))
	if seconds < 10 {
		t.Skip("requires explicit mixed-load window")
	}
	warm, _ := strconv.Atoi(os.Getenv("LANTERN_WARM_SECONDS"))
	var e *Engine
	if root := os.Getenv("LANTERN_MIXED_BACKUP_VOLUME"); root != "" {
		if !strings.HasPrefix(root, "/tmp/lantern-") || available(root) > 1<<30 {
			t.Fatal("expected bounded test mount")
		}
		b, x := os.MkdirTemp(root, "mixed-")
		must(t, x)
		t.Cleanup(func() { _ = os.RemoveAll(b) })
		e, x = start(Config{Data: t.TempDir(), Guard: t.TempDir(), Backups: b, Base: "http://127.0.0.1:8844/"}, true)
		must(t, x)
		t.Cleanup(func() {
			if err := e.close(); err != nil {
				t.Error(err)
			}
		})
		t.Log("available backup volume bytes", available(b))
	} else {
		e = testEngine(t)
	}
	owner := author(e)
	samples := &mixedMetrics{latency: map[string][]int64{}, failures: map[string]int{}}
	bodies := map[string]string{}
	for i := 0; i < 8000; i++ {
		src := "guide" + strconv.Itoa(i)
		raw := []byte(strings.Repeat("青禾 guide 新版本 2026。", 780) + src)
		h := sum(raw)
		must(t, os.WriteFile(e.Data+"/objects/"+h, raw, 0600))
		bodies[src] = h
	}
	secret := id()
	pw, x := e.auth.password(secret, "", true)
	must(t, x)
	data := bytes.Repeat([]byte("synthetic-media-"), 256*1024)
	h, x := e.saveObject(data)
	must(t, x)
	asset := Asset{Hash: h, Type: "video/mp4", Size: int64(len(data)), View: id(), Download: id(), Name: "clip.mp4"}
	basic, x := e.saveObject([]byte("独立暮雪"))
	must(t, x)
	fresh, x := e.saveObject([]byte("撤回样本"))
	must(t, x)
	mk := func(src, body string) *Page {
		return &Page{Doc: Doc{Source: src, Title: src, Alias: src, Body: body}, Approved: true, Access: id(), Version: 1, First: nowMS()}
	}
	var group []*Destination
	for i := 0; i < 214; i++ {
		kind := "share"
		if i < 12 {
			kind = "wiki"
		}
		d := newDest(kind)
		d.URL = e.Base + "s/" + id() + "/"
		if i < 12 {
			d.URL = e.Base + "wiki" + strconv.Itoa(i) + "/"
		}
		d.Name = "测试"
		d.Status = "live"
		if i == 0 {
			for k, b := range bodies {
				d.Pages[k] = mk(k, b)
			}
		} else {
			d.Pages["base"] = mk("base", basic)
		}
		if i == 2 {
			d.Pages["base"].Assets = []Asset{asset}
		}
		if i == 3 {
			for j := 0; j < 1000; j++ {
				s := "leaf" + strconv.Itoa(j)
				d.Pages[s] = mk(s, basic)
				d.Pages[s].Ancestors = []string{"book", "branch"}
			}
		}
		if i == 12 || i == 13 {
			d.Password = pw
		}
		group = append(group, d)
	}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error {
		s.Settings.Keep = 2
		s.Auth.Login = pw
		for _, d := range group {
			s.Dest[d.ID] = d
		}
		return nil
	}}))
	e.warm()
	cookie := httptest.NewRecorder()
	e.auth.issue(cookie, state(e), "author", owner.Generation, nowMS())
	admin := func(r Request) (M, bool) {
		w := httptest.NewRecorder()
		req := httptest.NewRequest("POST", e.Base+"api/v1/admin/action", bytes.NewReader(encode(r)))
		req.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
		req.Header.Set("X-Lantern", "1")
		req.AddCookie(cookie.Result().Cookies()[0])
		e.ServeHTTP(w, req)
		var out M
		return out, w.Code == 200 && json.Unmarshal(w.Body.Bytes(), &out) == nil
	}
	// Use independent approved destinations for warm traffic and fresh revocations.
	// All run on the same engine, writer, digest store and credential pools.
	hot := group[0]
	t.Logf("sample %ds warm %ds, withdrawals-vs-sites=10 withdrawals-vs-shares=200 independent-destinations=4 hot=8000 root=1000 gomaxprocs=%d", seconds, warm, runtime.GOMAXPROCS(0))
	start := time.Now()
	measurement := start.Add(time.Duration(warm) * time.Second)
	end := measurement.Add(time.Duration(seconds) * time.Second)
	ctx := make(chan struct{})
	var wg sync.WaitGroup
	defer func() { close(ctx); wg.Wait(); samples.print(t) }()
	launch := func(fn func()) { wg.Add(1); go func() { defer wg.Done(); fn() }() }
	for j := 0; j < 4; j++ {
		launch(func() {
			for {
				select {
				case <-ctx:
					return
				default:
				}
				w := &slowMedia{h: http.Header{}}
				ts := time.Now()
				e.ServeHTTP(w, httptest.NewRequest("GET", filePath(group[2], asset, "view"), nil))
				if w.written != len(data) {
					samples.mediaClosed.Add(1)
				}
				if ts.After(measurement) {
					samples.record("slow-media", time.Since(ts).Microseconds(), w.written == len(data) && w.code == 200)
				}
			}
		})
	}
	slots := make(chan struct{}, 20)
	launch(func() {
		tick := time.NewTicker(time.Second / 13)
		defer tick.Stop()
		for i := 0; ; i++ {
			select {
			case <-ctx:
				return
			case <-tick.C:
			}
			select {
			case slots <- struct{}{}:
			default:
				samples.record("saturated", 0, false)
				continue
			}
			n := i
			launch(func() {
				defer func() { <-slots }()
				ts := time.Now()
				u := hot.pageURL(hot.Pages["guide"+strconv.Itoa(n%8000)])
				label, marker := "page", "青禾"
				if n%13 < 3 {
					j := n % 13
					label = []string{"short", "mixed", "zero"}[j]
					u = hot.URL + "search?q=" + []string{"青禾", "青禾+guide+2026", "暮雪"}[j]
					marker = "8000 篇结果"
					if j == 2 {
						marker = "0 篇结果"
					}
				}
				code, body := visit(e, u)
				if ts.After(measurement) {
					samples.record(label, time.Since(ts).Microseconds(), code == 200 && strings.Contains(body, marker))
				}
			})
		}
	})
	launch(func() {
		tick := time.NewTicker(500 * time.Millisecond)
		defer tick.Stop()
		for i := 0; ; i++ {
			select {
			case <-ctx:
				return
			case <-tick.C:
			}
			n := i
			launch(func() {
				ts := time.Now()
				w := httptest.NewRecorder()
				r := httptest.NewRequest("POST", group[12+n%2].URL, strings.NewReader("password="+secret))
				r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
				r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
				r.RemoteAddr = fmt.Sprintf("192.0.2.%d:8012", 1+(n%24))
				e.ServeHTTP(w, r)
				if ts.After(measurement) {
					kind := "password"
					if w.Code != 303 {
						kind = fmt.Sprintf("password-%d", w.Code)
						if strings.Contains(w.Body.String(), "稍后") {
							kind = "password-throttled"
						}
					}
					samples.record(kind, time.Since(ts).Microseconds(), w.Code == 303)
				}
			})
			if n%60 == 0 {
				launch(func() {
					for j := 0; j < 10; j++ {
						if j > 0 {
							select {
							case <-ctx:
								return
							case <-time.After(100 * time.Millisecond):
							}
						}
						launch(func() {
							ts := time.Now()
							w := httptest.NewRecorder()
							r := httptest.NewRequest("POST", group[12+j%2].URL, strings.NewReader("password=invalid"))
							r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
							r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
							e.ServeHTTP(w, r)
							if strings.Contains(w.Body.String(), "稍后") {
								samples.limited.Add(1)
							}
							if ts.After(measurement) {
								samples.record("wrong-password", time.Since(ts).Microseconds(), w.Code == 401)
							}
						})
					}
				})
			}
		}
	})
	for time.Now().Before(measurement) {
		time.Sleep(min(time.Second, time.Until(measurement)))
	}
	if os.Getenv("LANTERN_MIXED_COLD") == "all" {
		e.projection.entries.Clear()
		e.corpus.Clear()
		t.Log("all transient normalized text and derived projection entries cleared")
	} else if os.Getenv("LANTERN_MIXED_COLD") == "1" {
		e.corpus.Clear()
		t.Log("normalized text in-memory cache cleared; per-process body projection retained")
	}
	launch(func() {
		tick := time.NewTicker(500 * time.Millisecond)
		defer tick.Stop()
		bytesOnDisk := func(root string) uint64 {
			var bytes uint64
			entries, _ := os.ReadDir(root)
			for _, entry := range entries {
				if !entry.IsDir() {
					if info, err := entry.Info(); err == nil {
						bytes += uint64(info.Size())
					}
				}
			}
			return bytes
		}
		for {
			select {
			case <-ctx:
				return
			case <-tick.C:
			}
			samples.maxData = max(samples.maxData, bytesOnDisk(e.Data))
			samples.maxGuard = max(samples.maxGuard, bytesOnDisk(e.Guard))
			samples.backupWorking = max(samples.backupWorking, bytesOnDisk(e.Backups))
			if f, x := os.Stat(filepath.Join(e.Data, "platform.db-wal")); x == nil {
				samples.maxWAL = max(samples.maxWAL, uint64(f.Size()))
			}
		}
	})
	// Leave headroom under the same per-author 30/min reauthentication budget, including replays.
	stride := max(3, seconds/110)
	next := time.Now()
	backupN := 0
	for round := 0; time.Now().Before(end); round++ {
		if time.Now().Before(next) {
			time.Sleep(min(time.Until(next), time.Until(end)))
		}
		if !time.Now().Before(end) {
			break
		}
		next = next.Add(time.Duration(stride) * time.Second)
		src := "new" + id()
		must(t, e.write(Change{Action: "fixture", Apply: func(s *State, t int64) error {
			for j, d := range group {
				if j == 0 || j == 2 || j == 12 || j == 13 {
					continue
				}
				d = s.Dest[d.ID]
				d.Pages[src] = mk(src, fresh)
				d.Revision++
			}
			return nil
		}}))
		stale, _, x := e.read()
		must(t, x)
		stale.Reader = group[1].ID
		type links struct{ old, safe string }
		checked := make([]links, 0, 210)
		for _, initial := range group {
			d := stale.S.Dest[initial.ID]
			if d.Pages[src] == nil {
				continue
			}
			old, safe := d.pageURL(d.Pages[src]), d.pageURL(d.Pages["base"])
			status(t, e, old, 200, "撤回样本", "")
			status(t, e, safe, 200, "独立暮雪", "撤回样本")
			checked = append(checked, links{old, safe})
		}
		if len(checked) != 210 {
			t.Fatal("fresh fixture is not fully readable")
		}
		var bg chan error
		if round%35 == 0 {
			bg = make(chan error, 1)
			backupN++
			go func() {
				ts := time.Now()
				_, err := e.backup()
				samples.record("backup", time.Since(ts).Microseconds(), err == nil)
				bg <- err
			}()
			time.Sleep(60 * time.Millisecond)
		}
		r := Request{Action: "withdraw", Source: src, Terminate: true, ID: id(), Reauth: secret}
		var atP int64
		waiting := true
		e.hook = func(phase string) {
			if phase == "intent" && waiting {
				waiting = false
				begin := time.Now()
				status(t, e, checked[0].old, 404, "", "撤回样本")
				status(t, e, checked[0].safe, 200, "独立暮雪", "撤回样本")
				samples.record("R-probe", time.Since(begin).Microseconds(), !e.allow(stale, 0))
			}
			if phase == "P" && atP == 0 {
				atP = nowMS()
			}
		}
		ts := time.Now()
		out, ok := admin(r)
		e.hook = nil
		if !ok {
			t.Fatal("fresh withdrawal did not complete")
		}
		samples.record("A0-P", (atP-ts.UnixMilli())*1000, atP > 0)
		samples.record("R-P", (atP-int64(out["Accepted"].(float64)))*1000, atP > 0)
		samples.record("P-K", time.Since(ts).Microseconds()-(atP-ts.UnixMilli())*1000, true)
		samples.record("A0-R", (int64(out["Accepted"].(float64))-ts.UnixMilli())*1000, true)
		samples.record("A0-K", time.Since(ts).Microseconds(), out["State"] == "done" && len(out["Effects"].([]any)) == 210)
		if waiting {
			t.Fatal("no in-flight denial probe")
		}
		for _, pair := range checked {
			status(t, e, pair.old, 404, "", "撤回样本")
			status(t, e, pair.safe, 200, "独立暮雪", "撤回样本")
		}
		samples.completed.Add(1)
		if round%10 == 0 {
			t.Log("complete fresh samples", round+1)
		}
		if round%5 == 0 {
			ts = time.Now()
			result, success := admin(r)
			samples.record("replay", time.Since(ts).Microseconds(), success && result["State"] == "done")
			ts = time.Now()
			_, success = admin(Request{Action: "query", ID: r.ID})
			samples.record("query", time.Since(ts).Microseconds(), success)
			r.ID = id()
			ts = time.Now()
			rechecked, success := admin(r)
			samples.record("already-closed-new-id", time.Since(ts).Microseconds(), success && rechecked["State"] == "done")
		}
		if bg != nil {
			must(t, <-bg)
		}
		if round == 0 {
			docs := make([]Material, 100)
			for i := range docs {
				docs[i] = sample("batch"+strconv.Itoa(i), "公开测试")
			}
			ts := time.Now()
			publishDocs(t, e, Intent{Target: group[5].ID}, docs...)
			samples.record("publish-100", time.Since(ts).Microseconds(), true)
			observer := grantDevice(t, e, group[3].ID, "view")
			rule := Observer{ID: id(), Root: "branch", Class: "restriction", Device: observer.ID}
			sendAction(t, e, owner, Request{Action: "observeRule", Observer: rule})
			evidence := Request{Action: "challenge", Source: "branch", Sources: []string{"book"}, Kind: "restriction", Root: rule.ID, Mode: "draft", Order: 1, Epoch: 1, Proof: sum([]byte("draft"))}
			token, x := e.observe(observer, evidence)
			must(t, x)
			evidence.Action = "observe"
			evidence.Challenge = token.(M)["Challenge"].(string)
			ts = time.Now()
			_, x = e.observe(observer, evidence)
			must(t, x)
			samples.record("close-1000", time.Since(ts).Microseconds(), len(state(e).Dest[group[3].ID].Pages) == 1)
		}
		if round == 1 {
			point := e.maintenance.Points[0]
			ts = time.Now()
			plan, x := e.maintain(owner, Request{Action: "drill", Target: group[4].ID, Backup: point.Name})
			must(t, x)
			_, x = e.maintain(owner, Request{Action: "restore", ID: id(), Target: group[4].ID, Backup: point.Name, Revision: state(e).Seq, Terminate: true, Confirm: plan.(M)["Plan"].(string)})
			must(t, x)
			change(t, e, group[4], Request{Action: "activate", Selected: []string{"base"}})
			samples.record("drill-restore-reopen", time.Since(ts).Microseconds(), true)
		}
		var memory runtime.MemStats
		runtime.ReadMemStats(&memory)
		samples.maxHeap = max(samples.maxHeap, memory.HeapSys)
		var total uint64
		for _, point := range e.maintenance.Points {
			total += uint64(point.Bytes)
		}
		samples.maxBackup = max(samples.maxBackup, total)
	}
	t.Log("periodic full backups", backupN, "fresh A/B reads before and after", samples.completed.Load()*840)
}
