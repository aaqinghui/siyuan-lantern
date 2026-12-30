package main

import (
	"strings"
	"testing"
)

func TestSiblingSitesAndAliasLifetime(t *testing.T) {
	e := testEngine(t)
	for _, kind := range []string{"manual", "blog"} {
		var sites []*Destination
		for _, name := range []string{"first", "second"} {
			d := live(t, e, kind, kind+name)
			d = change(t, e, d, Request{Action: "editSite", Name: "同名站", URL: d.URL, Policy: Policy{"on", "off", "on"}})
			a, b, c := sample("A", name+"甲"), sample("B", name+"乙"), sample("C", name+"丙")
			a.Order = 1
			b.Order = 2
			c.Order = 3
			if name == "second" {
				b.Order = 3
				c.Order = 2
			}
			d = publishDocs(t, e, Intent{Target: d.ID}, a, b, c)
			sites = append(sites, d)
		}
		first, second := sites[0], sites[1]
		if kind == "blog" {
			status(t, e, first.URL+"feed", 200, "合成A", second.URL)
			status(t, e, second.URL+"feed", 200, "合成A", first.URL)
		} else {
			for i, d := range sites {
				_, body := visit(e, d.pageURL(d.Pages["A"]))
				after := strings.Split(body, "下一篇")
				expected := "合成B"
				if i > 0 {
					expected = "合成C"
				}
				if len(after) != 2 || !strings.Contains(after[1], expected) {
					t.Fatal("chapter order")
				}
			}
			change(t, e, second, Request{Action: "remove", Sources: []string{"C"}})
			status(t, e, second.pageURL(second.Pages["A"]), 200, "合成B", "合成C")
		}
		second = change(t, e, second, Request{Action: "stop"})
		status(t, e, second.URL, 404, "", "合成A")
		if kind == "blog" {
			status(t, e, first.URL+"feed", 200, "合成A", second.URL)
			status(t, e, second.URL+"feed", 404, "", "合成A")
		}
		old := first.pageURL(first.Pages["A"])
		first = change(t, e, first, Request{Action: "article", Source: "A", Name: "更名", Alias: "a", Approved: true, Position: 2})
		status(t, e, old, 200, "更名", "second甲")
		first = change(t, e, first, Request{Action: "article", Source: "A", Name: "更名", Alias: "new", Approved: true, Keep: true})
		status(t, e, old, 302, "", "")
		change(t, e, first, Request{Action: "remove", Sources: []string{"A"}})
		status(t, e, old, 404, "", "更名")
		status(t, e, first.pageURL(first.Pages["A"]), 404, "", "更名")
	}
}

func TestMovedOutOfCoveredRoots(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	d := live(t, e, "wiki", "roots")
	a := sample("A", "移动稿")
	a.Ancestors = []string{"book", "tree", "sub"}
	a.Parent = "sub"
	d = publishDocs(t, e, Intent{Target: d.ID, Root: "sub", Kind: "tree"}, a)
	d = publishDocs(t, e, Intent{Target: d.ID, Root: "tree", Kind: "tree"}, a)
	fixed := publishDocs(t, e, Intent{Target: "new"}, a)
	watcher := grantDevice(t, e, "new", "view")
	rule := Observer{ID: id(), Root: "book", Class: "path", Device: watcher.ID}
	sendAction(t, e, p, Request{Action: "observeRule", Observer: rule})
	move := func(order int64, path []string) {
		r := Request{Action: "challenge", Source: "A", Sources: path, Kind: "path", Mode: "moved", Epoch: 1, Order: order, Root: rule.ID, Proof: digest(path)}
		c, x := e.observe(watcher, r)
		must(t, x)
		r.Action = "observe"
		r.Challenge = c.(M)["Challenge"].(string)
		_, x = e.observe(watcher, r)
		must(t, x)
	}
	link := d.pageURL(d.Pages["A"])
	move(1, []string{"book", "tree"})
	current := state(e).Dest[d.ID].Pages["A"]
	if current == nil || current.Primary != "tree" || current.Parent == "sub" {
		t.Fatal("wrong remaining root")
	}
	status(t, e, link, 200, "移动稿", "")
	move(2, []string{"book", "other"})
	status(t, e, link, 404, "", "移动稿")
	status(t, e, fixed.URL, 200, "合成A", "")
	if state(e).currentPath(Doc{Source: "A", Ancestors: a.Ancestors}) {
		t.Fatal("stale location accepted")
	}
}
func TestMixedCurrentAndUnknownRecovery(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	a := sample("A", "甲")
	known := publishDocs(t, e, Intent{Target: "new", Password: id(), Duration: 3600000}, a)
	unknown := publishDocs(t, e, Intent{Target: "new"}, sample("B", "乙"))
	before, x := e.backup()
	must(t, x)
	oldSecret := known.Password
	known = change(t, e, known, Request{Action: "protect", Mode: "password", Password: id()})
	must(t, e.write(Change{Action: "loss-fixture", Apply: func(s *State, n int64) error { delete(s.Dest, unknown.ID); return nil }}))
	plan, x := e.maintain(p, Request{Action: "drill", Backup: before.ID})
	must(t, x)
	_, x = e.maintain(p, Request{Action: "restore", ID: id(), Backup: before.ID, Terminate: true, Confirm: plan.(M)["Plan"].(string), Revision: state(e).Seq})
	must(t, x)
	if state(e).Dest[unknown.ID] != nil {
		t.Fatal("unproven destination revived")
	}
	restored := change(t, e, known, Request{Action: "reopen"})
	if restored.URL != known.URL || restored.Password == oldSecret || restored.Password != known.Password || restored.Deadline != known.Deadline {
		t.Fatal("trusted destination altered")
	}
	status(t, e, unknown.URL, 404, "", "合成B")
	status(t, e, known.URL, 401, "验证访问密码", "合成A")
}
