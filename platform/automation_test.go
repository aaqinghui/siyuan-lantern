package main

import (
	"strings"
	"testing"
)

func TestAuthorizedFutureFactsAndOverlap(t *testing.T) {
	e := testEngine(t)
	owner := author(e)
	d := live(t, e, "wiki", "new")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("First", "基准稿"))
	a := grantDevice(t, e, d.ID, strings.Fields("view preview update publish sync")...)
	b := grantDevice(t, e, d.ID, strings.Fields("view preview update publish sync")...)
	n := nowMS() + 1000
	e.clock = func() int64 { return n }
	rules := map[string]Observer{}
	for _, kind := range []string{"path", "restriction", "private"} {
		rule := Observer{ID: id(), Root: "book", Device: a.ID, Class: kind}
		sendAction(t, e, owner, Request{Action: "observeRule", Observer: rule})
		rules[kind] = rule
	}
	d = change(t, e, d, Request{Action: "sync", Mode: "all", Root: "book", Owner: b.ID})
	n += 1000
	for _, mode := range []string{"created", "clear", "moved"} {
		src := "New" + mode
		for kind, rule := range rules {
			s := "clear"
			if kind == "path" {
				s = mode
			}
			r := Request{ID: id(), Action: "challenge", Source: src, Sources: []string{"book"}, Kind: kind, Mode: s, Proof: sum([]byte(src + s)), Root: rule.ID, Epoch: 1, Order: 1}
			if _, x := e.observe(b, r); x == nil {
				t.Fatal("publisher assumed evidence ownership")
			}
			if s == "created" {
				r.Target = d.ID
				r.Scope = "book"
				plan, err := e.reserveCreate(a, r)
				must(t, err)
				r.Permit = plan["Permit"].(string)
			}
			token, x := e.observe(a, r)
			must(t, x)
			r.Challenge = token.(M)["Challenge"].(string)
			r.Action = "observe"
			_, x = e.observe(a, r)
			must(t, x)
		}
		doc := sample(src, "新稿")
		r := stagePages(t, e, b, Intent{Target: d.ID, Root: "book", Kind: "book", Auto: true}, doc)
		n += 59000
		if _, x := e.publishing(b, r); x == nil {
			t.Fatal("unstable")
		}
		n += 2000
		_, x := e.publishing(b, r)
		if (x == nil) != (mode == "created") {
			t.Fatal("first observation mistaken for creation", mode, x)
		}
	}
	other := Observer{ID: id(), Root: "sub", Device: b.ID, Class: "private"}
	sendAction(t, e, owner, Request{Action: "observeRule", Observer: other})
	doc := Doc{Source: "future", Ancestors: []string{"book", "sub"}}
	if _, ok := state(e).observer(doc, "private"); ok {
		t.Fatal("ambiguous observer")
	}
	root := rules["private"]
	root.Epoch = 1
	root.Exclude = []string{"sub"}
	sendAction(t, e, owner, Request{Action: "observeRule", Observer: root})
	if rule, ok := state(e).observer(doc, "private"); !ok || rule.Device != b.ID {
		t.Fatal("boundary not applied")
	}
}
func TestAtomicCompetingUpdates(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "wiki", "atomic")
	p := author(e)
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("A", "原文"))
	changeA := sample("A", "版本甲")
	second := sample("A", "版本乙")
	first := stagePages(t, e, p, Intent{Target: d.ID}, changeA)
	next := stagePages(t, e, p, Intent{Target: d.ID}, second)
	sendAction(t, e, p, first)
	if _, x := e.publishing(p, next); x != conflict {
		t.Fatal("stale document")
	}
	if sendAction(t, e, p, Request{Action: "query", ID: next.ID})["State"] != "conflict" {
		t.Fatal("conflict lost")
	}
	if sendAction(t, e, p, stagePages(t, e, p, Intent{Target: d.ID}, changeA))["State"] != "unchanged" {
		t.Fatal("duplicate version")
	}
	status(t, e, d.pageURL(d.Pages["A"]), 200, "版本甲", "版本乙")
	held := stagePages(t, e, p, Intent{Target: d.ID}, second)
	atG, release := make(chan bool), make(chan bool)
	e.hook = func(s string) {
		if s == "G" {
			select {
			case <-atG:
				return
			default:
				close(atG)
				<-release
			}
		}
	}
	done := make(chan error, 1)
	go func() { _, x := e.publishing(p, held); done <- x }()
	<-atG
	stop, x := e.stop(Barrier{Kind: "withdraw", Source: "A"}, noop)
	must(t, x)
	close(release)
	if <-done != conflict {
		t.Fatal("old intention after R")
	}
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "版本乙")
	sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Terminate: true})
	e.finishStop(stop)
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "版本甲")
}
func TestUntrustedMaterialAndOrigin(t *testing.T) {
	e := testEngine(t)
	for _, raw := range []string{"<script>fail()</script>", "{: custom-private=\"1\"}", "((20261230100000-private))", "/assets/hidden.png", "[open](javascript:bad)", "[[ref:12]]"} {
		if _, x := e.prepare("author", id(), sample("T", raw)); x == nil {
			t.Fatal("unhandled content")
		}
	}
	a := sample("Safe", "<img src=\"https://external.invalid/\">\n\n[外链](https://external.invalid/)")
	a.Title = "<script>标题</script>"
	if _, x := e.prepare("author", id(), a); x == nil {
		t.Fatal("unsafe title")
	}
	a.Title = "测试"
	d := publishDocs(t, e, Intent{Target: "new", Single: true}, a)
	_, html := visit(e, d.URL)
	if strings.Contains(html, "<img src=\"https://external.invalid") || !strings.Contains(html, "noreferrer") {
		t.Fatal("external media")
	}
}
