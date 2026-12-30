package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func author(e *Engine) Principal {
	v, n, _ := e.read()
	return Principal{"author", v.S.Auth.Generation, n + 86400000, v.S.Recovery}
}
func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func state(e *Engine) *State { v, _, _ := e.read(); return v.S }
func sendAction(t *testing.T, e *Engine, p Principal, r Request) M {
	t.Helper()
	if r.ID == "" {
		r.ID = id()
	}
	switch r.Action {
	case "begin", "stage", "commit", "query", "cancel", "group":
		res, x := e.publishing(p, r)
		must(t, x)
		return res.(guarded).data.(M)
	default:
		res, x := e.command(p, r)
		must(t, x)
		return res.(M)
	}
}
func stagePages(t *testing.T, e *Engine, p Principal, i Intent, docs ...Material) Request {
	t.Helper()
	for _, m := range docs {
		i.Sources = append(i.Sources, m.Source)
	}
	if i.Kind == "" {
		i.Kind = "book"
		i.Root = "book"
	}
	r := Request{Action: "begin", ID: id(), Intent: i}
	a := sendAction(t, e, p, r)
	b := sendAction(t, e, p, Request{Action: "stage", ID: r.ID, Confirm: a["Confirm"].(string), Docs: docs})
	return Request{Action: "commit", ID: r.ID, Confirm: b["Confirm"].(string)}
}
func publishDocs(t *testing.T, e *Engine, i Intent, docs ...Material) *Destination {
	t.Helper()
	p := author(e)
	r := stagePages(t, e, p, i, docs...)
	result := sendAction(t, e, p, r)
	return state(e).Dest[result["Target"].(string)]
}
func sample(src, body string) Material {
	return Material{Source: src, Title: "合成" + src, Markdown: body, Alias: strings.ToLower(src), Ancestors: []string{"book"}}
}
func visit(e *Engine, url string) (int, string) {
	req := httptest.NewRequest("GET", url, nil)
	w := httptest.NewRecorder()
	e.ServeHTTP(w, req)
	return w.Code, w.Body.String()
}
func status(t *testing.T, e *Engine, url string, code int, yes, no string) {
	t.Helper()
	c, b := visit(e, url)
	if c != code || !strings.Contains(b, yes) || no != "" && strings.Contains(b, no) {
		t.Fatalf("status %d want %d, expected content=%v, prohibited content=%v", c, code, strings.Contains(b, yes), no != "" && strings.Contains(b, no))
	}
}
func TestWithdrawAndAbort(t *testing.T) {
	for _, follow := range []bool{false, true} {
		e := testEngine(t)
		a := author(e)
		first := sample("A", "青禾")
		c := sample("C", "[[ref:0]] 其余")
		c.Refs = []Reference{{Source: "A"}}
		d := publishDocs(t, e, Intent{Target: "new", Follow: follow}, first, sample("B", "暮雪"), c)
		single := publishDocs(t, e, Intent{Target: "new", Single: true, Follow: follow}, first)
		oldA, oldB, oldC := d.pageURL(d.Pages["A"]), d.pageURL(d.Pages["B"]), d.pageURL(d.Pages["C"])
		status(t, e, oldC, 200, "合成A", "")
		pending := stagePages(t, e, a, Intent{Target: "new"}, first)
		sendAction(t, e, a, Request{Action: "withdraw", Source: "A", Terminate: true})
		for _, u := range []string{oldA, single.URL} {
			status(t, e, u, 404, "", "青禾")
		}
		status(t, e, d.URL, 200, "合成B", "合成A")
		status(t, e, oldB, 200, "暮雪", "青禾")
		status(t, e, oldC, 200, "未公开引用", "合成A")
		status(t, e, d.URL+"search?q=青禾", 200, "0 篇结果", "合成A")
		if sendAction(t, e, a, pending)["State"] != "blocked" {
			t.Fatal("replay")
		}
	}
}
func TestDeadlinesAndCancellation(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	n := nowMS()
	e.clock = func() int64 { return n }
	c := stagePages(t, e, p, Intent{Target: "new", Duration: 86400000}, sample("A", "正文"))
	n += 10000
	r := sendAction(t, e, p, c)
	until := n + 86400000
	if r["Deadline"] != until {
		t.Fatal("duration before decision")
	}
	n += 10000
	if sendAction(t, e, p, c)["Deadline"] != until {
		t.Fatal("replay renewed")
	}
	if sendAction(t, e, p, Request{Action: "cancel", ID: c.ID})["State"] != "done" {
		t.Fatal("commit lost")
	}
	d := state(e).Dest[r["Target"].(string)]
	late := Request{Action: "protect", ID: id(), Revision: d.Revision, Target: d.ID, Mode: "deadline", Extend: true}
	e.hook = func(s string) {
		if s == "G" {
			n = until
		}
	}
	if _, x := e.command(p, late); x == nil {
		t.Fatal("late extension")
	}
	status(t, e, d.URL, 404, "", "正文")
	e.hook = nil
	p = author(e)
	o := stagePages(t, e, p, Intent{Target: "new"}, sample("A", "正文"))
	sendAction(t, e, p, Request{Action: "cancel", ID: o.ID})
	if sendAction(t, e, p, o)["State"] != "cancelled" {
		t.Fatal("late commit")
	}
}
func TestCrashPoints(t *testing.T) {
	for _, phase := range []string{"intent", "G", "V", "witness", "P"} {
		t.Run(phase, func(t *testing.T) {
			e := testEngine(t)
			e.hook = func(s string) {
				if s == phase {
					panic("cut")
				}
			}
			func() {
				defer func() {
					if recover() == nil {
						t.Fatal("did not stop")
					}
				}()
				_ = e.write(Change{Action: "test", Apply: noop})
			}()
			e.closed = true
			e.release()
			if _, x := start(e.Config, false); x == nil {
				t.Fatal("unverified restart")
			}
			db, x := openDB(filepath.Join(e.Guard, "journal.db"))
			must(t, x)
			defer db.Close()
			var count int
			must(t, db.QueryRow("select count(*) from decisions where seq=1").Scan(&count))
			if (phase == "P") != (count == 1) {
				t.Fatal("wrong witness")
			}
		})
	}
}
func TestRestorePreservesCurrentMembers(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "甲"))
	b, x := e.backup()
	must(t, x)
	next := publishDocs(t, e, Intent{Target: d.ID, Remove: []string{"A"}}, sample("B", "乙"))
	u := next.pageURL(next.Pages["B"])
	plan, x := e.maintain(p, Request{Action: "drill", Backup: b.ID})
	must(t, x)
	status(t, e, u, 200, "乙", "甲")
	_, x = e.maintain(p, Request{Action: "restore", Backup: b.ID, Terminate: true, Confirm: plan.(M)["Plan"].(string), Revision: state(e).Seq})
	must(t, x)
	v := state(e).Dest[d.ID]
	if v.Pages["A"] != nil || v.Status != "held" || v.Pages["B"] == nil {
		t.Fatal("empty intersection")
	}
	sendAction(t, e, author(e), Request{Action: "reopen", Target: d.ID, Revision: v.Revision})
	status(t, e, u, 200, "乙", "甲")
	old := filepath.Join(e.Backups, b.ID+".lamp")
	must(t, os.Truncate(old, 8))
	e.checkPoints()
	if len(e.maintenance.Points) != 1 {
		t.Fatal("corrupt snapshot")
	}
}
func TestCutDuringWithdrawal(t *testing.T) {
	for _, phase := range []string{"intent", "G", "witness"} {
		t.Run(phase, func(t *testing.T) {
			e := testEngine(t)
			p := author(e)
			d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "青禾"), sample("B", "暮雪"))
			u := d.pageURL(d.Pages["A"])
			b := d.pageURL(d.Pages["B"])
			status(t, e, u, 200, "青禾", "")
			entered := make(chan bool)
			resume := make(chan bool)
			done := make(chan error, 2)
			e.hook = func(s string) {
				if s == phase {
					select {
					case <-entered:
						return
					default:
						close(entered)
						<-resume
					}
				}
			}
			go func() { done <- e.write(Change{Action: "test", Apply: noop}) }()
			<-entered
			go func() {
				_, x := e.command(p, Request{Action: "withdraw", ID: id(), Source: "A", Terminate: true})
				done <- x
			}()
			defer func() {
				select {
				case <-resume:
				default:
					close(resume)
				}
			}()
			start := time.Now()
			for {
				view, _, _ := e.read()
				if view.blocked(d, d.Pages["A"]) {
					break
				}
				if time.Since(start) > 250*time.Millisecond {
					t.Fatal("blocked R")
				}
				time.Sleep(time.Millisecond)
			}
			status(t, e, u, 404, "", "青禾")
			status(t, e, b, 200, "暮雪", "青禾")
			status(t, e, d.URL+"search?q=青禾", 200, "0 篇结果", "合成A")
			close(resume)
			must(t, <-done)
			must(t, <-done)
		})
	}
}
func TestProtectedIsolation(t *testing.T) {
	e := testEngine(t)
	secret := id()
	one := publishDocs(t, e, Intent{Target: "new", Password: secret}, sample("A", "私有正文"))
	two := publishDocs(t, e, Intent{Target: "new", Password: id()}, sample("A", "另一份"))
	req := httptest.NewRequest("POST", one.URL, strings.NewReader("password="+secret))
	req.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	w := httptest.NewRecorder()
	e.ServeHTTP(w, req)
	if w.Code != 303 {
		t.Fatal(w.Code)
	}
	cookie := w.Result().Cookies()[0]
	check := func(u string, expected int) {
		req := httptest.NewRequest(http.MethodGet, u, nil)
		req.AddCookie(cookie)
		w := httptest.NewRecorder()
		e.ServeHTTP(w, req)
		body, _ := io.ReadAll(w.Result().Body)
		if w.Code != expected || expected != 200 && strings.Contains(string(body), "私有正文") {
			t.Fatal(w.Code)
		}
	}
	check(one.URL, 200)
	check(two.URL, 401)
	sendAction(t, e, author(e), Request{Action: "protect", ID: id(), Target: one.ID, Mode: "password", Revision: one.Revision, Password: id()})
	check(one.URL, 401)
}
