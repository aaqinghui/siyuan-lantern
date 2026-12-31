package main

import (
	"maps"
	"slices"
)

// State generations are immutable once published. Copy each mutable collection
// directly instead of allocating a second serialized database for each write.
// The durable store still encodes and verifies the same complete snapshots.
func copyDoc(d Doc) Doc {
	d.TableEvidence = slices.Clone(d.TableEvidence)
	d.Selections = slices.Clone(d.Selections)
	for j := range d.Selections {
		d.Selections[j].Cells = slices.Clone(d.Selections[j].Cells)
	}
	d.Snippets = maps.Clone(d.Snippets)
	d.Ancestors = slices.Clone(d.Ancestors)
	d.Tags = slices.Clone(d.Tags)
	d.Blocks = slices.Clone(d.Blocks)
	d.Assets = slices.Clone(d.Assets)
	d.Refs = slices.Clone(d.Refs)
	return d
}
func copyState(s *State) *State {
	n := *s
	n.Auth.Trusted = maps.Clone(s.Auth.Trusted)
	if s.Auth.Draft != nil {
		draft := *s.Auth.Draft
		n.Auth.Draft = &draft
	}
	n.Barriers = maps.Clone(s.Barriers)
	n.Retired = maps.Clone(s.Retired)
	n.Events = slices.Clone(s.Events)
	n.Observers = maps.Clone(s.Observers)
	for id, a := range n.Observers {
		a.Exclude = slices.Clone(a.Exclude)
		n.Observers[id] = a
	}
	n.Facts = maps.Clone(s.Facts)
	for id, a := range n.Facts {
		a.Path = slices.Clone(a.Path)
		n.Facts[id] = a
	}
	n.Devices = maps.Clone(s.Devices)
	for id, d := range n.Devices {
		x := *d
		x.Grants = maps.Clone(d.Grants)
		for k, g := range x.Grants {
			g.Rights = slices.Clone(g.Rights)
			g.Members = slices.Clone(g.Members)
			g.Roots = slices.Clone(g.Roots)
			g.Blocked = slices.Clone(g.Blocked)
			g.Manual = maps.Clone(g.Manual)
			x.Grants[k] = g
		}
		n.Devices[id] = &x
	}
	n.Dest = maps.Clone(s.Dest)
	for id, d := range n.Dest {
		x := *d
		x.Redirects = slices.Clone(d.Redirects)
		x.Exclude = slices.Clone(d.Exclude)
		x.First = maps.Clone(d.First)
		x.Removed = maps.Clone(d.Removed)
		x.Scopes = maps.Clone(d.Scopes)
		for k, sc := range x.Scopes {
			item := *sc
			item.Baseline = maps.Clone(sc.Baseline)
			x.Scopes[k] = &item
		}
		x.Pages = maps.Clone(d.Pages)
		for k, page := range x.Pages {
			item := *page
			item.Doc = copyDoc(page.Doc)
			item.Roots = slices.Clone(page.Roots)
			item.Old = slices.Clone(page.Old)
			x.Pages[k] = &item
		}
		n.Dest[id] = &x
	}
	n.Ops = maps.Clone(s.Ops)
	for id, o := range n.Ops {
		x := *o
		x.Intent.Sources = slices.Clone(o.Intent.Sources)
		x.Intent.Remove = slices.Clone(o.Intent.Remove)
		x.Published = maps.Clone(o.Published)
		x.Docs = slices.Clone(o.Docs)
		for j, doc := range x.Docs {
			x.Docs[j] = copyDoc(doc)
		}
		x.Children = slices.Clone(o.Children)
		x.Effects = slices.Clone(o.Effects)
		n.Ops[id] = &x
	}
	return &n
}
