package main

import (
	"slices"
	"strings"
	"testing"
)

func TestProjectionIsNotAuthority(t *testing.T) {
	e := testEngine(t)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "青禾"), sample("B", "独立"))
	a := d.Pages["A"]
	e.warm()
	if e.projection.file == nil {
		t.Skip("disk headroom insufficient")
	}
	v, ok := e.projection.entries.Load(a.Body)
	if !ok {
		t.Fatal("no projection")
	}
	rec := v.(record)
	e.corpus.Clear()
	_, x := e.projection.file.WriteAt([]byte("injected"), rec.offset)
	must(t, x)
	status(t, e, d.URL+"search?q=青禾", 200, "1 篇结果", "injected")
	sendAction(t, e, author(e), Request{Action: "withdraw", Source: "A", Terminate: true})
	status(t, e, d.URL+"search?q=青禾", 200, "0 篇结果", "合成A")
}
func TestScopeOnlyExit(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	d := live(t, e, "wiki", "exit")
	a := sample("A", "原文")
	a.Ancestors = []string{"book", "tree"}
	d = publishDocs(t, e, Intent{Target: d.ID, Root: "tree", Kind: "tree"}, a)
	double := live(t, e, "wiki", "double")
	double = publishDocs(t, e, Intent{Target: double.ID, Root: "tree", Kind: "tree"}, a)
	double = publishDocs(t, e, Intent{Target: double.ID, Root: "book", Kind: "book"}, a)
	actor := grantDevice(t, e, d.ID, strings.Fields("view preview update")...)
	rule := Observer{ID: id(), Root: "tree", Device: actor.ID, Class: "path"}
	sendAction(t, e, p, Request{Action: "observeRule", Observer: rule})
	observe := func(mode string, order int64) error {
		r := Request{Action: "challenge", Kind: "path", Mode: mode, Source: "A", Sources: a.Ancestors, Root: rule.ID, Order: order, Epoch: 1, Proof: sum([]byte(mode))}
		v, x := e.observe(actor, r)
		if x != nil {
			return x
		}
		r.Challenge = v.(M)["Challenge"].(string)
		r.Action = "observe"
		_, x = e.observe(actor, r)
		return x
	}
	if observe("left", 1) == nil {
		t.Fatal("no prior authority")
	}
	must(t, observe("clear", 1))
	must(t, observe("left", 2))
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "原文")
	status(t, e, double.pageURL(double.Pages["A"]), 200, "原文", "")
	if !slices.Equal(state(e).Dest[double.ID].Pages["A"].Roots, []string{"book"}) {
		t.Fatal("unrelated coverage lost")
	}
	if state(e).currentPath(aDoc(a)) {
		t.Fatal("stale location accepted")
	}
}
func aDoc(m Material) Doc { return Doc{Source: m.Source, Ancestors: m.Ancestors} }
