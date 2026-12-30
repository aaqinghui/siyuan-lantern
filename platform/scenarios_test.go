package main

import (
	"bytes"
	"fmt"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func site(t *testing.T, e *Engine, kind, path string) *Destination {
	t.Helper()
	r := sendAction(t, e, author(e), Request{Action: "site", Name: "合成" + kind, Kind: kind, URL: e.Base + path + "/"})
	return state(e).Dest[r["Target"].(string)]
}
func change(t *testing.T, e *Engine, d *Destination, r Request) *Destination {
	t.Helper()
	r.Target = d.ID
	r.Revision = state(e).Dest[d.ID].Revision
	sendAction(t, e, author(e), r)
	return state(e).Dest[d.ID]
}
func live(t *testing.T, e *Engine, kind, path string) *Destination {
	return change(t, e, site(t, e, kind, path), Request{Action: "activate"})
}
func grantDevice(t *testing.T, e *Engine, target string, rights ...string) Principal {
	t.Helper()
	p := Principal{id(), 1, nowMS() + 86400000, 0}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, t int64) error {
		s.Devices[p.ID] = &Device{ID: p.ID, Status: "active", Generation: p.Generation, Until: p.Until, Grants: map[string]Grant{target: {Rights: rights, Epoch: 1}}}
		return nil
	}}))
	return p
}
func TestContinuousDualWiki(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	clock := nowMS()
	e.clock = func() int64 { return clock }
	blog := live(t, e, "blog", "log")
	wiki := live(t, e, "wiki", "wiki")
	manual := live(t, e, "manual", "help")
	guide := sample("Guide", "初版")
	guide.Alias = "install"
	for _, d := range []*Destination{blog, wiki, manual} {
		publishDocs(t, e, Intent{Target: d.ID}, guide)
	}
	share := publishDocs(t, e, Intent{Target: "new", Duration: 3600000, Single: true}, guide)
	check := func(d *Destination, yes, no string) {
		t.Helper()
		current := state(e).Dest[d.ID]
		status(t, e, current.pageURL(current.Pages["Guide"]), 200, yes, no)
	}
	for _, d := range []*Destination{blog, wiki, manual, share} {
		check(d, "初版", "青禾")
	}
	clock += 1000
	guide.Markdown = "青禾"
	blog = publishDocs(t, e, Intent{Target: blog.ID}, guide)
	check(blog, "青禾", "初版")
	for _, d := range []*Destination{wiki, manual, share} {
		check(d, "初版", "青禾")
	}
	wiki = publishDocs(t, e, Intent{Target: wiki.ID}, guide)
	device := grantDevice(t, e, wiki.ID, "view", "preview", "update")
	wiki = change(t, e, wiki, Request{Action: "sync", Root: "book", Mode: "members", Owner: device.ID})
	extra := sample("Help", "手册专有")
	id1 := id()
	begin := sendAction(t, e, p, Request{Action: "begin", ID: id1, Intent: Intent{Target: manual.ID, Kind: "book", Root: "book", Sources: []string{"Guide", "Help"}}})
	extra.Files = []Upload{{Name: "说明.txt", Hash: sum([]byte("new")), Size: 3}}
	if _, x := e.publishing(p, Request{Action: "stage", ID: id1, Confirm: begin["Confirm"].(string), Docs: []Material{guide, extra}}); x == nil {
		t.Fatal("missing file accepted")
	}
	check(manual, "初版", "青禾")
	check(wiki, "青禾", "初版")
	sendAction(t, e, p, Request{Action: "cancel", ID: id1})
	full := []byte("new")
	extra.Markdown += " [[file:0]]"
	id2 := id()
	a := sendAction(t, e, p, Request{Action: "begin", ID: id2, Intent: Intent{Target: manual.ID, Kind: "book", Root: "book", Sources: []string{"Guide", "Help"}}})
	req := httptest.NewRequest("POST", "/?op="+id2+"&hash="+sum(full)+"&part=0", bytes.NewReader(full))
	_, x := e.upload(p, req)
	must(t, x)
	staged := sendAction(t, e, p, Request{Action: "stage", ID: id2, Confirm: a["Confirm"].(string), Docs: []Material{guide, extra}})
	sendAction(t, e, p, Request{Action: "commit", ID: id2, Confirm: staged["Confirm"].(string)})
	check(manual, "青禾", "初版")
	manual = state(e).Dest[manual.ID]
	oldGuide := manual.pageURL(manual.Pages["Guide"])
	manual = change(t, e, manual, Request{Action: "remove", Sources: []string{"Guide"}})
	status(t, e, manual.pageURL(manual.Pages["Help"]), 200, "手册专有", "青禾")
	clock = share.Deadline
	status(t, e, share.URL, 404, "", "初版")
	other := live(t, e, "wiki", "other")
	wiki = change(t, e, wiki, Request{Action: "sync", Root: "book", Mode: "manual", Owner: device.ID})
	original := wiki.pageURL(wiki.Pages["Guide"])
	guide.Markdown = "暮雪"
	other = publishDocs(t, e, Intent{Target: other.ID}, guide)
	clock += 61000
	verify := func() {
		t.Helper()
		status(t, e, original, 200, "青禾", "暮雪")
		check(blog, "青禾", "暮雪")
		status(t, e, oldGuide, 404, "", "青禾")
		status(t, e, share.URL, 404, "", "初版")
		for _, d := range []*Destination{wiki, other} {
			good, bad := "青禾", "暮雪"
			if d.ID == other.ID {
				good, bad = bad, good
			}
			status(t, e, d.URL+"search?q="+good, 200, "1 篇结果", "0 篇结果")
			status(t, e, d.URL+"search?q="+bad, 200, "0 篇结果", "1 篇结果")
		}
	}
	verify()
	old := other.pageURL(other.Pages["Guide"])
	other = change(t, e, other, Request{Action: "editSite", Name: "乙", URL: e.Base + "moved/"})
	status(t, e, old, 404, "", "暮雪")
	verify()
	old = other.pageURL(other.Pages["Guide"])
	first := other.Pages["Guide"].First
	other = change(t, e, other, Request{Action: "remove", Sources: []string{"Guide"}})
	status(t, e, old, 404, "", "暮雪")
	clock += 1000
	other = publishDocs(t, e, Intent{Target: other.ID}, guide)
	if other.Pages["Guide"].First != first || other.pageURL(other.Pages["Guide"]) == old {
		t.Fatal("first or access reused")
	}
	verify()
	for _, action := range []string{"stop", "activate", "delete", "restoreSite", "activate"} {
		other = change(t, e, other, Request{Action: action, Selected: []string{"Guide"}})
		if action == "activate" {
			verify()
		} else {
			status(t, e, other.URL, 404, "", "暮雪")
			status(t, e, original, 200, "青禾", "暮雪")
		}
	}
	b, x := e.backup()
	must(t, x)
	plan, x := e.maintain(p, Request{Action: "drill", Backup: b.ID, Target: other.ID})
	must(t, x)
	_, x = e.maintain(p, Request{Action: "restore", ID: id(), Target: other.ID, Backup: b.ID, Confirm: plan.(M)["Plan"].(string), Revision: state(e).Seq, Terminate: true})
	must(t, x)
	status(t, e, other.URL, 404, "", "暮雪")
	other = change(t, e, other, Request{Action: "activate", Selected: []string{"Guide"}})
	verify()
}
func TestListingPolicies(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "blog", "posts")
	m := sample("A", "独有青禾")
	m.Title = "文章标记"
	m.Summary = "RSS摘要"
	d = publishDocs(t, e, Intent{Target: d.ID}, m)
	u := d.pageURL(d.Pages["A"])
	for _, upper := range []string{"off", "on"} {
		d = change(t, e, d, Request{Action: "editSite", Name: "博客", URL: d.URL, Policy: Policy{upper, upper, upper}})
		for _, v := range []string{"", "on", "off"} {
			for _, i := range []string{"", "on", "off"} {
				for _, f := range []string{"", "on", "off"} {
					d = change(t, e, d, Request{Action: "article", Alias: "a", Source: "A", Approved: true, Policy: Policy{v, i, f}})
					discovered := upper == "on" && v != "off"
					for _, pair := range []struct {
						path, marker string
						ok           bool
					}{{"", "文章标记", discovered}, {"search?q=青禾", "1 篇结果", discovered}, {"feed", "RSS摘要", discovered && f != "off"}, {"sitemap", "<loc>", discovered && i != "off"}} {
						_, body := visit(e, d.URL+pair.path)
						if strings.Contains(body, pair.marker) != pair.ok {
							t.Fatal("visibility", upper, v, i, f, pair.path)
						}
					}
					code, body := visit(e, u)
					if code != 200 || !strings.Contains(body, "独有青禾") || strings.Contains(body, "og:title") != (discovered && i != "off") {
						t.Fatal("direct or card")
					}
				}
			}
		}
	}
}
func TestConcurrentRemovalRights(t *testing.T) {
	e := testEngine(t)
	for _, extra := range []bool{false, true} {
		d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "甲"), sample("B", "乙"))
		rights := strings.Fields("view preview update protect remove")
		if extra {
			rights = append(rights, "revoke")
		}
		actor := grantDevice(t, e, d.ID, rights...)
		stale := Request{ID: id(), Action: "remove", Target: d.ID, Sources: []string{"B"}, Revision: d.Revision}
		sendAction(t, e, actor, Request{ID: id(), Action: "remove", Target: d.ID, Sources: []string{"A"}, Revision: d.Revision})
		if _, x := e.command(actor, stale); x != conflict {
			t.Fatal("stale removal")
		}
		stale.Revision = state(e).Dest[d.ID].Revision
		if _, x := e.command(actor, stale); x != review {
			t.Fatal("unconfirmed last member")
		}
		stale.Terminate = true
		if _, x := e.command(actor, stale); (x == nil) != extra {
			t.Fatal("wrong right")
		}
		if extra {
			status(t, e, d.URL, 404, "", "乙")
		} else {
			status(t, e, d.URL, 200, "合成B", "合成A")
			if _, x := e.command(actor, Request{ID: id(), Action: "protect", Target: d.ID, Revision: stale.Revision, Mode: "deadline", Deadline: 1, Terminate: true}); x != review {
				t.Fatal("immediate expiration")
			}
			if state(e).Dest[d.ID].Deadline != 0 {
				t.Fatal("deadline changed")
			}
		}
	}
}
func TestPermitEpochAndBlindProjection(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "book")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("A", "正文"), sample("B", "隐藏"))
	actor := grantDevice(t, e, d.ID, "view", "preview", "update")
	r := Request{ID: id(), Action: "begin", Intent: Intent{Target: d.ID, Root: "book", Kind: "book", Sources: []string{"A"}}}
	permit, x := e.authorize(state(e), actor, r, nowMS())
	must(t, x)
	r.Permit = permit.(M)["Permit"].(string)
	g := state(e).grant(actor.ID, d.ID)
	g.Members = []string{"A"}
	sendAction(t, e, author(e), Request{Action: "grant", Actor: actor.ID, Target: d.ID, Grant: g, Epoch: 1})
	v, n, _ := e.read()
	before := encode(e.snapshot(actor, v, n)["Dest"])
	change(t, e, d, Request{Action: "remove", Sources: []string{"B"}})
	v, _, _ = e.read()
	after := encode(e.snapshot(actor, v, n)["Dest"])
	if !bytes.Equal(before, after) {
		t.Fatal("hidden membership disclosure")
	}
	g.Members = nil
	sendAction(t, e, author(e), Request{Action: "grant", Actor: actor.ID, Target: d.ID, Grant: g, Epoch: 2})
	if _, x = e.publishing(actor, r); x == nil {
		t.Fatal("re-authorized first packet")
	}
}
func TestEvidenceAndInheritedClosure(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	dev := grantDevice(t, e, "new", "view", "preview", "create")
	parent := sample("Root", "父页")
	child := sample("Child", "子页")
	child.Ancestors = append(child.Ancestors, "Root")
	child.Parent = "Root"
	follow := publishDocs(t, e, Intent{Target: "new", Follow: true}, parent, child)
	fixed := publishDocs(t, e, Intent{Target: "new"}, parent, child)
	site := live(t, e, "wiki", "help")
	site = publishDocs(t, e, Intent{Target: site.ID}, parent, child)
	rule := Observer{ID: id(), Root: "book", Device: dev.ID, Class: "restriction"}
	sendAction(t, e, p, Request{Action: "observeRule", Observer: rule})
	proposal := Request{Action: "challenge", ID: id(), Source: "Root", Sources: []string{"book"}, Epoch: 1, Kind: "restriction", Mode: "draft", Root: rule.ID, Proof: sum([]byte("draft")), Order: 1}
	token, x := e.observe(dev, proposal)
	must(t, x)
	proposal.Action = "observe"
	proposal.Challenge = token.(M)["Challenge"].(string)
	_, x = e.observe(dev, proposal)
	must(t, x)
	if len(state(e).Dest[site.ID].Pages) != 0 || state(e).Dest[follow.ID].Status != "revoked" {
		t.Fatal("subtree remains")
	}
	status(t, e, fixed.URL, 200, "合成Child", "")
	status(t, e, follow.URL, 404, "", "合成Root")
	if _, x = e.observe(dev, proposal); x == nil {
		t.Fatal("old report")
	}
	if _, x = e.publishing(p, Request{Action: "begin", ID: id(), Intent: Intent{Target: "new", Kind: "doc", Root: "Child", Sources: nil}}); x == nil {
		t.Fatal("empty")
	}
}
func TestUnknownImportAndEvidenceLoss(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "manual", "main")
	publishDocs(t, e, Intent{Target: d.ID}, sample("M", "manual"))
	share := publishDocs(t, e, Intent{Target: "new"}, sample("S", "secret"))
	b, x := e.backup()
	must(t, x)
	path := filepath.Join(e.Backups, b.ID+".lamp")
	fresh := testEngine(t)
	must(t, fresh.importUnknown(path, filepath.Join(e.Guard, "backup.key")))
	status(t, fresh, share.URL, 404, "", "secret")
	for _, d := range state(fresh).Dest {
		if d.share() || d.Status != "draft" || d.Pages["M"].Hold == "" {
			t.Fatal("unknown revived")
		}
	}
	_, x = e.guard.Exec("delete from decisions where seq=?", b.Snapshot.Seq)
	must(t, x)
	e.checkPoints()
	if len(e.maintenance.Points) != 0 {
		t.Fatal("invalid proof accepted")
	}
}
func TestSiteCleanupFailureAndReassignment(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "manual", "clean")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("M", "private"))
	u := d.pageURL(d.Pages["M"])
	path := filepath.Join(e.Data, "objects", d.Pages["M"].Body)
	d = change(t, e, d, Request{Action: "delete"})
	if d.CleanAt-d.Deleted != 30*86400000 {
		t.Fatal("retention")
	}
	must(t, os.Remove(path))
	must(t, os.Mkdir(path, 0700))
	must(t, os.WriteFile(filepath.Join(path, "test"), nil, 0600))
	d = change(t, e, d, Request{Action: "purge", Terminate: true})
	if d.Status != "cleaning" || state(e).route(d.URL, "", true) == nil {
		t.Fatal("cleanup released")
	}
	must(t, os.RemoveAll(path))
	change(t, e, d, Request{Action: "purge", Terminate: true})
	if state(e).route(d.URL, "", false) == nil {
		t.Fatal("no reuse warning")
	}
	sendAction(t, e, author(e), Request{Action: "site", Name: "new", Kind: "wiki", URL: d.URL, Reuse: true})
	status(t, e, u, 404, "", "private")
	for _, bad := range []string{"admin", "api", "s", "wiki/a", "../x", "hello%2Fx", "p", "file", "search", "proof"} {
		if _, x := canonical(e.Base + bad); x == nil {
			t.Fatal(bad)
		}
	}
}
func TestReferenceClosedAndManualReopen(t *testing.T) {
	e := testEngine(t)
	a := sample("A", "甲")
	b := sample("B", "乙")
	c := sample("C", "嵌入 [[ref:0]]")
	c.Refs = []Reference{{Source: "A", Required: true}}
	d := publishDocs(t, e, Intent{Target: "new"}, a, b, c)
	u := d.pageURL(d.Pages["C"])
	other := d.pageURL(d.Pages["B"])
	r := sendAction(t, e, author(e), Request{Action: "withdraw", Terminate: true, Source: "A"})
	if r["State"] != "pending_review" {
		t.Fatal("premature K")
	}
	status(t, e, u, 404, "", "嵌入")
	status(t, e, other, 200, "乙", "合成A")
	c.Markdown = "安全内容"
	c.Refs = nil
	publishDocs(t, e, Intent{Target: d.ID}, c)
	must(t, e.verifyWithdrawal(author(e), r["ID"].(string)))
	status(t, e, u, 200, "安全内容", "合成A")
	if !slices.ContainsFunc(state(e).Events, func(ev Event) bool { return ev.Action == "verified" }) {
		t.Fatal(fmt.Sprint("no K"))
	}
}
