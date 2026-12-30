package main

import (
	"bytes"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestScopeTakeoverManualSeparate(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "guide")
	a, b := sample("A", "原甲"), sample("B", "原乙")
	for _, doc := range []Material{a, b} {
		d = publishDocs(t, e, Intent{Target: d.ID, Kind: "doc", Root: doc.Source}, doc)
	}
	rights := strings.Fields("view preview publish update sync")
	p, q := grantDevice(t, e, d.ID, rights...), grantDevice(t, e, d.ID, rights...)
	n := nowMS() + 1000
	e.clock = func() int64 { return n }
	for _, root := range []string{"A", "B"} {
		d = change(t, e, d, Request{Action: "sync", Owner: p.ID, Root: root, Mode: "members"})
	}
	must(t, e.write(Change{Action: "grant", Apply: func(s *State, t int64) error {
		for _, class := range []string{"path", "private", "restriction"} {
			rule := Observer{ID: id(), Class: class, Device: p.ID, Epoch: 1, Root: "book"}
			s.Observers[rule.ID] = rule
			for _, src := range []string{"A", "B"} {
				s.Facts[key(src, class)] = Fact{Rule: rule.ID, Device: p.ID, Epoch: 1, Order: 1, Version: 1, Kind: "clear", Path: []string{"book"}}
			}
		}
		return nil
	}}))
	a.Markdown = "手动更新"
	b.Markdown = "自动更新"
	intent := func(src string, auto bool) Intent { return Intent{Auto: auto, Root: src, Kind: "doc", Target: d.ID} }
	old := stagePages(t, e, p, intent("A", true), a)
	other := stagePages(t, e, p, intent("B", true), b)
	d = change(t, e, d, Request{Action: "sync", Owner: q.ID, Root: "A", Mode: "members"})
	n += 61000
	if _, x := e.publishing(p, old); x == nil {
		t.Fatal("takeover failed")
	}
	if sendAction(t, e, p, other)["State"] != "done" {
		t.Fatal("unrelated owner stopped")
	}
	sendAction(t, e, p, stagePages(t, e, p, intent("A", false), a))
	a.Markdown = "应停"
	b.Markdown = "还可发布"
	pending := stagePages(t, e, p, intent("A", false), a)
	accepted := stagePages(t, e, p, intent("B", false), b)
	sendAction(t, e, author(e), Request{Action: "manualScope", Target: d.ID, Actor: p.ID, Root: "A", Approved: false})
	if _, x := e.publishing(p, pending); x == nil {
		t.Fatal("manual stale")
	}
	sendAction(t, e, p, accepted)
	d = state(e).Dest[d.ID]
	status(t, e, d.pageURL(d.Pages["A"]), 200, "手动更新", "应停")
	status(t, e, d.pageURL(d.Pages["B"]), 200, "还可发布", "")
}
func TestBlockSnippetRecheck(t *testing.T) {
	e := testEngine(t)
	target := sample("A", "")
	c := sample("C", "参见 [[ref:0]]")
	c.Refs = []Reference{{Source: "A", Block: "paragraph"}}
	for _, kind := range []string{"share", "wiki", "blog"} {
		target.Markdown = "获准版本 " + kind
		target.Blocks = []string{"paragraph"}
		target.Snippets = map[string]string{"paragraph": target.Markdown}
		dest := "new"
		if kind != "share" {
			dest = live(t, e, kind, "t"+kind).ID
		}
		d := publishDocs(t, e, Intent{Target: dest}, target, c)
		u := d.pageURL(d.Pages["C"])
		status(t, e, u, 200, "获准版本 "+kind, "未公开引用")
		target.Markdown = "修改后的内容"
		target.Snippets = nil
		target.Blocks = nil
		publishDocs(t, e, Intent{Target: d.ID}, target)
		status(t, e, u, 200, "未公开引用", "获准版本")
	}
}
func TestReviewBlockedWhileSourcePending(t *testing.T) {
	e := testEngine(t)
	c := sample("C", "[[ref:0]]")
	c.Refs = []Reference{{Source: "A"}}
	d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "文"), c)
	k, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
	must(t, x)
	defer e.finishStop(k)
	v, n, _ := e.read()
	if n == 0 {
		t.Fatal("clock")
	}
	page := previewProjection(v, d)
	html := e.preview(page, page.Pages["C"])
	if strings.Contains(html, "合成A") || !strings.Contains(html, "未公开引用") {
		t.Fatal("preview crossed withdrawal")
	}
}
func TestPreciseTimeAndBackupEvidence(t *testing.T) {
	e := testEngine(t)
	n := nowMS() + 50
	e.clock = func() int64 { return n }
	p := author(e)
	d := publishDocs(t, e, Intent{Target: "new", Duration: 5000}, sample("A", "旧文"))
	old := d.Deadline
	e.hook = func(pt string) {
		if pt == "V" {
			n = old
		}
	}
	d = change(t, e, d, Request{Action: "protect", Mode: "deadline", Deadline: old + 2000, Extend: true})
	status(t, e, d.URL, 200, "合成A", "")
	e.hook = nil
	b, x := e.backup()
	must(t, x)
	if !e.registered(b) {
		t.Fatal("registration")
	}
	b.Snapshot.Dest[d.ID].Name = "替换清单"
	if e.registered(b) {
		t.Fatal("tampered manifest")
	}
	next := Request{Action: "protect", Mode: "deadline", Revision: d.Revision, Target: d.ID, Deadline: n + 500, ID: id()}
	e.hook = func(pt string) {
		if pt == "G" {
			n += 500
		}
	}
	if _, x = e.command(p, next); x == nil {
		t.Fatal("unconfirmed immediate expiry")
	}
	if state(e).Dest[d.ID].Deadline != old+2000 {
		t.Fatal("failed change applied")
	}
	status(t, e, d.URL, 200, "合成A", "")
}
func TestRestoreTightensProtection(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	n := nowMS() + 500
	e.clock = func() int64 { return n }
	d := publishDocs(t, e, Intent{Target: "new", Duration: 100000, Password: id()}, sample("A", "原版"))
	before := d.Deadline
	b, x := e.backup()
	must(t, x)
	n += 500
	d = change(t, e, d, Request{Action: "protect", Mode: "deadline", Extend: true, Deadline: 0})
	d = change(t, e, d, Request{Action: "protect", Mode: "password", Password: id()})
	password := d.Password
	plan, x := e.maintain(p, Request{Action: "drill", Backup: b.ID})
	must(t, x)
	_, x = e.maintain(p, Request{Action: "restore", Backup: b.ID, Terminate: true, Confirm: plan.(M)["Plan"].(string), Revision: state(e).Seq})
	must(t, x)
	current := state(e).Dest[d.ID]
	if current.Deadline != before || current.Password != password || current.Status != "held" || p.check(state(e), n) == nil {
		t.Fatal("restored authority")
	}
	current = change(t, e, current, Request{Action: "reopen"})
	status(t, e, current.URL, 401, "验证访问密码", "原版")
	n = before
	status(t, e, current.URL, 404, "", "原版")
}
func TestFileAuthorityVersions(t *testing.T) {
	e := testEngine(t)
	a := author(e)
	d := live(t, e, "blog", "blog")
	upload := func(target, body string) *Destination {
		m := sample("File", "[[file:0]]")
		m.Files = []Upload{{Name: "说明.txt", Hash: sum([]byte(body)), Size: int64(len(body))}}
		r := Request{ID: id(), Action: "begin", Intent: Intent{Target: target, Root: "book", Kind: "book", Sources: []string{"File"}}}
		start := sendAction(t, e, a, r)
		submit := func(text string) error {
			req := httptest.NewRequest("POST", "/?op="+r.ID+"&part=0&hash="+m.Files[0].Hash, bytes.NewBufferString(text))
			_, x := e.upload(a, req)
			return x
		}
		must(t, submit(body))
		must(t, submit(body))
		if submit("不同") != conflict {
			t.Fatal("changed part")
		}
		staged := sendAction(t, e, a, Request{Action: "stage", ID: r.ID, Docs: []Material{m}, Confirm: start["Confirm"].(string)})
		result := sendAction(t, e, a, Request{Action: "commit", ID: r.ID, Confirm: staged["Confirm"].(string)})
		return state(e).Dest[result["Target"].(string)]
	}
	d = upload(d.ID, "旧附件")
	share := upload("new", "旧附件")
	first := filePath(d, d.Pages["File"].Assets[0], "download")
	other := filePath(share, share.Pages["File"].Assets[0], "download")
	d = upload(d.ID, "新附件")
	status(t, e, first, 404, "", "旧附件")
	status(t, e, other, 200, "旧附件", "新附件")
	status(t, e, filePath(d, d.Pages["File"].Assets[0], "download"), 200, "新附件", "旧附件")
	change(t, e, share, Request{Action: "revoke", Terminate: true})
	for _, method := range []string{"HEAD", "GET"} {
		w := httptest.NewRecorder()
		r := httptest.NewRequest(method, other, nil)
		r.Header.Set("Range", "bytes=0-1")
		r.Header.Set("If-None-Match", "*")
		e.ServeHTTP(w, r)
		if w.Code != 404 || w.Header().Get("Content-Disposition") != "" || w.Header().Get("Content-Range") != "" {
			t.Fatal("asset disclosed")
		}
	}
}
func TestMissingWitnessAndCleanClose(t *testing.T) {
	e := testEngine(t)
	must(t, e.write(Change{Action: "test", Apply: noop}))
	must(t, e.close())
	must(t, inspectEvidence(e.Config))
	db, x := openDB(filepath.Join(e.Guard, "journal.db"))
	must(t, x)
	_, x = db.Exec("delete from decisions where seq=0")
	must(t, x)
	db.Close()
	if _, x = start(e.Config, false); x == nil {
		t.Fatal("gap reopened")
	}
	if inspectEvidence(e.Config) == nil {
		t.Fatal("undetected gap")
	}
}
func TestCapacityFailureKeepsLastSnapshot(t *testing.T) {
	e := testEngine(t)
	before, x := e.backup()
	must(t, x)
	path := filepath.Join(e.Guard, "backup.key")
	must(t, os.Rename(path, path+".held"))
	if _, x = e.backup(); x == nil {
		t.Fatal("missing key")
	}
	if e.maintenance.Valid != before.At || e.maintenance.Error == "" {
		t.Fatal("previous backup lost")
	}
}
