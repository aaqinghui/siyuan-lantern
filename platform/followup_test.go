package main

import (
	"bytes"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestFrozenSelectionAndCacheIsolation(t *testing.T) {
	e := testEngine(t)
	doc := sample("D", "介绍\n\n[[table:0]]")
	doc.Tables = []FrozenTable{{Columns: []string{"可见字段", "说明"}, Rows: [][]string{{"仅在甲处", "第一格 | 第二格"}, {"独立行", ""}}, Evidence: sum([]byte("evidence"))}}
	d := publishDocs(t, e, Intent{Target: "new"}, doc)
	doc.Tables[0].Rows[0][0] = "仅在乙处"
	other := publishDocs(t, e, Intent{Target: "new"}, doc)
	status(t, e, d.pageURL(d.Pages["D"]), 200, "<table>", "仅在乙处")
	status(t, e, d.URL+"search?q=仅在甲处", 200, "1 篇结果", "仅在乙处")
	status(t, e, other.URL+"search?q=仅在甲处", 200, "0 篇结果", "仅在乙处")
	doc.Tables[0].Rows[0][0] = "<script>bad</script>"
	if _, x := e.prepare("author", id(), doc); x == nil {
		t.Fatal("active cell")
	}
	doc.Tables[0].Rows[0] = []string{"missing column"}
	if _, x := e.prepare("author", id(), doc); x == nil {
		t.Fatal("ragged table")
	}
	doc.Tables = nil
	if _, x := e.prepare("author", id(), doc); x == nil {
		t.Fatal("unbound table slot")
	}
}
func TestUnknownReportAndExplicitSyncWithdrawal(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	doc := sample("A", "甲")
	site := live(t, e, "wiki", "root")
	site = publishDocs(t, e, Intent{Target: site.ID}, doc)
	fixed := publishDocs(t, e, Intent{Target: "new", Single: true}, doc)
	follow := publishDocs(t, e, Intent{Target: "new", Follow: true}, doc, sample("B", "乙"))
	watcher := grantDevice(t, e, site.ID, "view", "preview")
	v, n, _ := e.read()
	_, x := e.reportCheck(watcher, v, n, []CheckIssue{{site.ID, "A", "missing"}, {fixed.ID, "A", "missing"}, {site.ID, "A", "not a reason"}})
	must(t, x)
	if len(e.auth.reports[watcher.ID].Issues) != 1 {
		t.Fatal("diagnostic scope")
	}
	status(t, e, site.pageURL(site.Pages["A"]), 200, "甲", "")
	if _, x = e.command(watcher, Request{Action: "withdraw", ID: id(), Source: "A", Mode: "syncOnly", Terminate: true}); x == nil {
		t.Fatal("device became author")
	}
	r := sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Mode: "syncOnly", Terminate: true})
	if r["State"] != "done" || r["Checked"].(int64) == 0 {
		t.Fatal("not checked")
	}
	status(t, e, site.pageURL(site.Pages["A"]), 404, "", "甲")
	status(t, e, fixed.URL, 200, "甲", "")
	status(t, e, follow.pageURL(follow.Pages["B"]), 200, "乙", "合成A")
	status(t, e, follow.pageURL(follow.Pages["A"]), 404, "", "甲")
}
func TestReservationBoundToOwnerScopeAndEpoch(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "root")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("First", "原文"))
	a := grantDevice(t, e, d.ID, strings.Fields("view preview update publish sync")...)
	other := live(t, e, "wiki", "other")
	other = publishDocs(t, e, Intent{Target: other.ID}, sample("First", "原文"))
	sendAction(t, e, author(e), Request{Action: "grant", Actor: a.ID, Target: other.ID, Grant: Grant{Rights: strings.Fields("view preview update publish sync")}})
	var pathID string
	for _, kind := range []string{"path", "private", "restriction"} {
		rule := Observer{ID: id(), Root: "book", Class: kind, Device: a.ID}
		sendAction(t, e, author(e), Request{Action: "observeRule", Observer: rule})
		if kind == "path" {
			pathID = rule.ID
		}
	}
	for _, d := range []*Destination{d, other} {
		change(t, e, d, Request{Action: "sync", Owner: a.ID, Mode: "all", Root: "book"})
	}
	request := Request{Action: "challenge", Source: "Fresh", Sources: []string{"book"}, Scope: "book", Target: d.ID, Kind: "path", Mode: "created", Epoch: 1, Order: 1, Proof: sum([]byte("created")), Root: pathID}
	if _, x := e.observe(a, request); x == nil {
		t.Fatal("unreserved birth")
	}
	permit, x := e.reserveCreate(a, request)
	must(t, x)
	request.Permit = permit["Permit"].(string)
	token, x := e.observe(a, request)
	must(t, x)
	request.Action = "observe"
	request.Challenge = token.(M)["Challenge"].(string)
	change(t, e, d, Request{Action: "sync", Owner: a.ID, Mode: "manual", Root: "book"})
	change(t, e, d, Request{Action: "sync", Owner: a.ID, Mode: "all", Root: "book"})
	if _, x = e.observe(a, request); x == nil {
		t.Fatal("stale creation after re-enable")
	}
	request.Action = "challenge"
	request.Target = other.ID
	if _, x = e.observe(a, request); x == nil {
		t.Fatal("permit jumped to another site")
	}
	if state(e).Facts["Fresh/path"].Kind != "" {
		t.Fatal("failed reservation saved")
	}
}
func TestUnknownAndClaimConcurrency(t *testing.T) {
	e := testEngine(t)
	v, n, _ := e.read()
	if _, x := e.reportCheck(author(e), v, n, []CheckIssue{}); x == nil {
		t.Fatal("wrong authority")
	}
	// The server never accepts a device's reason text as content or evidence.
	if len(v.S.Ops) != 0 || len(v.S.Facts) != 0 {
		t.Fatal("untrusted state mutated")
	}
	proof, x := os.ReadFile(filepath.Join(e.Guard, "claim"))
	must(t, x)
	auth := Login{Action: "claim", Name: "隔离测试", Zone: "Asia/Shanghai", Password: id(), Proof: string(proof)}
	winners := make(chan bool, 2)
	for range 2 {
		go func() {
			_, err := e.identity(httptest.NewRecorder(), httptest.NewRequest("POST", e.Base+"api/v1/identity", nil), auth)
			winners <- err == nil
		}()
	}
	if (<-winners) == (<-winners) {
		t.Fatal("claim must have exactly one winner")
	}
	if _, err := e.identity(httptest.NewRecorder(), httptest.NewRequest("POST", e.Base+"api/v1/identity", nil), auth); err == nil {
		t.Fatal("claim proof reused")
	}
	if state(e).Auth.Claim != "" || state(e).Auth.Draft != nil {
		t.Fatal("draft or initial proof retained")
	}
}
func TestReaderAllowsUnrelatedMutationOnly(t *testing.T) {
	e := testEngine(t)
	a := publishDocs(t, e, Intent{Target: "new", Follow: true}, sample("A", "甲"))
	b := publishDocs(t, e, Intent{Target: "new"}, sample("B", "乙"))
	v, _, _ := e.read()
	v.Reader = b.ID
	k, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
	must(t, x)
	if !e.allow(v, 0) {
		t.Fatal("unrelated new barrier interrupted delivery")
	}
	v.Reader = a.ID
	if e.allow(v, 0) {
		t.Fatal("stale page escaped")
	}
	e.finishStop(k)
}
func TestLateDeadlineAndDataSeparation(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	now := nowMS() + 1000
	e.clock = func() int64 { return now }
	c := stagePages(t, e, p, Intent{Target: "new", Duration: 700}, sample("Timed", "短期"))
	e.hook = func(point string) {
		if point == "V" {
			now += 700
		}
	}
	result := sendAction(t, e, p, c)
	if result["Available"] != false || result["URL"] != nil {
		t.Fatal("address crossed current deadline")
	}
	e.hook = nil
	if !slices.ContainsFunc(state(e).Events, func(ev Event) bool { return ev.Action == "publish" }) {
		t.Fatal("historic decision missing")
	}
	if bytes.Contains(encode(state(e).Events), []byte("短期")) {
		t.Fatal("activity leak")
	}
}

func TestDrillEmptyAndRestrictedDestinations(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	empty := live(t, e, "manual", "simple")
	protected := publishDocs(t, e, Intent{Target: "new", Password: id(), Duration: 3600000, Single: true}, sample("Member", "合成内容"))
	b, x := e.backup()
	must(t, x)
	at := state(e).Seq
	plan, x := e.maintain(p, Request{Action: "drill", Backup: b.ID, Target: empty.ID})
	must(t, x)
	rows := plan.(M)["Rows"].([]string)
	if len(rows) != 1 || !strings.Contains(rows[0], "备份中为空站") || state(e).Seq != at || state(e).Dest[empty.ID].Status != "live" {
		t.Fatal("empty site review must be explicit and read only")
	}
	all, x := e.maintain(p, Request{Action: "drill", Backup: b.ID})
	must(t, x)
	visible := strings.Join(all.(M)["Rows"].([]string), " ")
	if !strings.Contains(visible, "较早截止时间") || !strings.Contains(visible, "保留当前保护") || strings.Contains(visible, protected.Password) || strings.Contains(visible, protected.URL) {
		t.Fatal("protected difference or credential handling")
	}
	_, x = e.maintain(p, Request{Action: "restore", ID: id(), Backup: b.ID, Target: empty.ID, Confirm: plan.(M)["Plan"].(string), Revision: at, Terminate: true})
	must(t, x)
	if state(e).Dest[empty.ID].Status != "stopped" || state(e).Dest[protected.ID].Session != protected.Session || len(e.maintenance.Points) < 2 {
		t.Fatal("unrelated destination changed or safety point missing")
	}
}

func TestAutomaticBodyUpdatePreservesAuthorChoices(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "order")
	m := sample("A", "初版")
	m.Order = 37
	m.TitleFixed = true
	m.Title = "对外标题"
	m.Summary = "核定摘要"
	m.Tags = []string{"公开"}
	m.Stamp = "old"
	d = publishDocs(t, e, Intent{Target: d.ID}, m)
	p := grantDevice(t, e, d.ID, "view", "preview", "publish", "update", "sync")
	n := nowMS() + 100
	e.clock = func() int64 { return n }
	d = change(t, e, d, Request{Action: "sync", Root: "book", Owner: p.ID, Mode: "members"})
	for _, class := range []string{"path", "restriction", "private"} {
		rule := Observer{ID: id(), Root: "book", Device: p.ID, Class: class}
		sendAction(t, e, author(e), Request{Action: "observeRule", Observer: rule})
		r := Request{Action: "challenge", Kind: class, Root: rule.ID, Mode: "clear", Order: 1, Epoch: 1, Proof: sum([]byte(class)), Source: "A", Sources: []string{"book"}}
		issued, x := e.observe(p, r)
		must(t, x)
		r.Action = "observe"
		r.Challenge = issued.(M)["Challenge"].(string)
		_, x = e.observe(p, r)
		must(t, x)
	}
	edited := sample("A", "第二稿")
	edited.Order = 5
	edited.Stamp = "edited"
	auto := Intent{Auto: true, Target: d.ID}
	cmd := stagePages(t, e, p, auto, edited)
	n += 61000
	sendAction(t, e, p, cmd)
	fresh := state(e).Dest[d.ID].Pages["A"]
	if fresh.Title != m.Title || fresh.Order != m.Order || !fresh.TitleFixed || fresh.Summary != m.Summary || !slices.Equal(fresh.Tags, m.Tags) || fresh.Version != 2 {
		t.Fatal("automatic update changed title, navigation or summary")
	}
	edited.Order = 99
	edited.Stamp = "new-local-revision"
	cmd = stagePages(t, e, p, auto, edited)
	n += 61000
	if sendAction(t, e, p, cmd)["State"] != "unchanged" {
		t.Fatal("sibling insertion changed publication")
	}
	fresh = state(e).Dest[d.ID].Pages["A"]
	if fresh.Version != 2 || fresh.Stamp != edited.Stamp || fresh.Order != 37 {
		t.Fatal("stale stamp or automatic reorder")
	}
	fixed := change(t, e, d, Request{Action: "article", Source: "A", Alias: "a", Approved: true, Position: 7, Mode: "fixedOrder"})
	edited.Order = 11
	next := publishDocs(t, e, Intent{Target: fixed.ID}, edited)
	if next.Pages["A"].Order != 7 {
		t.Fatal("ignored admin order")
	}
	change(t, e, next, Request{Action: "article", Source: "A", Alias: "a", Approved: true, Position: 7, Mode: "sourceOrder"})
	if publishDocs(t, e, Intent{Target: fixed.ID}, edited).Pages["A"].Order != 11 {
		t.Fatal("manual order could not be released")
	}
}

func TestAutoRequiresOriginalAndNormalizedAssetIdentity(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "blog", "asset")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("F", "首稿"))
	p := grantDevice(t, e, d.ID, "view", "preview", "publish", "update", "sync")
	d = change(t, e, d, Request{Action: "sync", Root: "book", Owner: p.ID, Mode: "members"})
	s := clone(state(e))
	doc := s.Dest[d.ID].Pages["F"]
	for _, class := range []string{"path", "private", "restriction"} {
		rule := Observer{ID: id(), Class: class, Device: p.ID, Epoch: 1, Root: "book"}
		s.Observers[rule.ID] = rule
		s.Facts[key(doc.Source, class)] = Fact{Rule: rule.ID, Device: p.ID, Epoch: 1, Order: 1, Version: 1, Kind: "clear", Path: []string{"book"}}
	}
	doc.Cover = "0"
	doc.Assets = []Asset{{Hash: sum([]byte("normalized")), InputHash: sum([]byte("original")), Name: "图.png", Type: "image/png"}}
	now := nowMS()
	op := &Operation{Actor: p.ID, Intent: Intent{Auto: true, Root: "book", Target: d.ID}, Staged: now - 61000}
	if !s.approvedAuto(op, doc.Doc, doc, now) {
		t.Fatal("unchanged attachment refused")
	}
	for _, change := range []func(*Doc){
		func(a *Doc) { a.Assets[0].InputHash = sum([]byte("different input")) },
		func(a *Doc) { a.Assets[0].Hash = sum([]byte("different output")) },
		func(a *Doc) { a.Assets[0].Name = "另一张图.png" },
		func(a *Doc) { a.Assets[0].Type = "image/gif" },
		func(a *Doc) { a.Cover = "" },
		func(a *Doc) { a.Assets = nil },
	} {
		after := clone(doc.Doc)
		change(&after)
		if s.approvedAuto(op, after, doc, now) {
			t.Fatal("file or cover changed without new review")
		}
	}
}

func TestConfirmedDeleteAndMissingNeighbors(t *testing.T) {
	e := testEngine(t)
	authorID := author(e)
	d := live(t, e, "wiki", "records")
	a, b, c := sample("A", "已证实删除"), sample("B", "读取暂时失败"), sample("C", "没有变化")
	d = publishDocs(t, e, Intent{Target: d.ID}, a, b, c)
	fixed := publishDocs(t, e, Intent{Target: "new", Single: true}, a)
	follow := publishDocs(t, e, Intent{Target: "new", Follow: true}, a)
	watcher := grantDevice(t, e, d.ID, "view", "preview", "publish", "update")
	rule := Observer{ID: id(), Device: watcher.ID, Class: "path", Root: "book"}
	sendAction(t, e, authorID, Request{Action: "observeRule", Observer: rule})
	submit := func(src, kind string, order int64, path ...string) error {
		r := Request{Action: "challenge", Scope: "history-delete-v1", Source: src, Sources: path, Root: rule.ID, Kind: "path", Mode: kind, Epoch: 1, Order: order, Proof: digest([]any{src, path, kind, order})}
		token, x := e.observe(watcher, r)
		if x != nil {
			return x
		}
		r.Action = "observe"
		r.Challenge = token.(M)["Challenge"].(string)
		_, x = e.observe(watcher, r)
		return x
	}
	if submit("A", "deleted", 1, "book") == nil {
		t.Fatal("accepted deletion without prior identity")
	}
	must(t, submit("A", "clear", 1, "book"))
	if submit("A", "deleted", 2, "book", "elsewhere") == nil {
		t.Fatal("accepted deletion without the same observed path")
	}
	pending := stagePages(t, e, watcher, Intent{Target: d.ID}, a, b)
	current, n, x := e.read()
	must(t, x)
	_, x = e.reportCheck(watcher, current, n, []CheckIssue{{Target: d.ID, Source: "B", Reason: "missing"}})
	must(t, x)
	status(t, e, d.pageURL(d.Pages["A"]), 200, "已证实删除", "")
	must(t, submit("A", "deleted", 2, "book"))
	if _, x = e.publishing(watcher, pending); x == nil {
		t.Fatal("stale batch crossed a confirmed deletion")
	}
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "已证实删除")
	status(t, e, follow.URL, 404, "", "已证实删除")
	status(t, e, fixed.URL, 200, "已证实删除", "")
	status(t, e, d.pageURL(d.Pages["B"]), 200, "读取暂时失败", "已证实删除")
	status(t, e, d.pageURL(d.Pages["C"]), 200, "没有变化", "已证实删除")
	if state(e).Dest[d.ID].Pages["B"].Version != 1 || state(e).Dest[d.ID].Pages["C"].Version != 1 {
		t.Fatal("unrelated versions changed")
	}
	must(t, submit("A", "clear", 3, "book"))
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "已证实删除")
}
