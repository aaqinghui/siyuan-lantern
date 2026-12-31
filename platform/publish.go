package main

import (
	"os"
	"slices"
	"strings"
)

func signature(doc Doc) string {
	c := copyDoc(doc)
	c.Stamp = ""
	c.SourceTitleMark, c.SourceOrderMark = "", ""
	c.SourceBodyMark, c.Selections = "", nil
	c.Alias = ""
	if len(c.Tags) == 0 {
		c.Tags = nil
	}
	if len(c.Blocks) == 0 {
		c.Blocks = nil
	}
	if len(c.Snippets) == 0 {
		c.Snippets = nil
	}
	if len(c.Refs) == 0 {
		c.Refs = nil
	}
	if len(c.Assets) == 0 {
		c.Assets = nil
	}
	for i := range c.Assets {
		a := &c.Assets[i]
		a.View = ""
		a.Thumb = ""
		a.Download = ""
	}
	for i := range c.Refs {
		r := &c.Refs[i]
		r.Access = ""
		r.Signature = ""
	}
	return digest(c)
}
func baseline(s *State, o *Operation) string {
	i := o.Intent
	d := s.Dest[i.Target]
	g := s.grant(o.Actor, i.Target)
	vals := []any{s.Install, s.Recovery, o.ID, o.Actor, i, g.Epoch}
	if dev := s.Devices[o.Actor]; dev != nil {
		vals = append(vals, dev.Generation)
	}
	if !i.Auto {
		vals = append(vals, g.Manual[i.Root])
	}
	if d != nil {
		vals = append(vals, d.Epoch, d.Recovery)
		if d.share() && !i.Auto || len(i.Remove) > 0 || i.Expand {
			vals = append(vals, d.Revision)
		}
		if i.Auto {
			if sc := d.Scopes[i.Root]; sc != nil {
				vals = append(vals, sc.Root, sc.Mode, sc.Kind, sc.Owner, sc.Epoch, sc.Started)
				for _, src := range i.Sources {
					vals = append(vals, sc.Baseline[src])
				}
			}
		}
	}
	for _, k := range append(slices.Clone(i.Sources), i.Remove...) {
		path := s.Facts[key(k, "path")].Path
		if path == nil && d != nil && d.Pages[k] != nil {
			path = d.Pages[k].Ancestors
		}
		vals = append(vals, s.Barriers[k], s.factStamp(Doc{Source: k, Ancestors: path}))
		if d != nil {
			vals = append(vals, d.Removed[k], d.Pages[k])
		}
	}
	return digest(vals)
}
func validBase(s *State, o *Operation) bool { return o.Base == baseline(s, o) }
func stageStamp(s *State, o *Operation) string {
	d := s.Dest[o.Intent.Target]
	vals := []any{o.Base, o.Docs}
	var next map[string]int
	for _, doc := range o.Docs {
		vals = append(vals, s.factStamp(doc))
		if !o.Intent.Auto {
			g := s.grant(o.Actor, o.Intent.Target)
			for _, src := range append(slices.Clone(doc.Ancestors), doc.Source) {
				vals = append(vals, g.Manual[src])
			}
		}
		if d != nil {
			// A preview that proposed an appended position must not commit it
			// on top of another member inserted since that review.
			if !o.Intent.Auto && d.Pages[doc.Source] == nil {
				if next == nil {
					next = nextSiblingOrders(d)
				}
				vals = append(vals, next[doc.Parent])
			}
			for _, r := range doc.Refs {
				vals = append(vals, d.Pages[r.Source])
			}
			var back []string
			for _, page := range d.Pages {
				for _, r := range page.Refs {
					if r.Source == doc.Source {
						back = append(back, digest(page))
					}
				}
			}
			slices.Sort(back)
			vals = append(vals, back)
		}
	}
	return digest(vals)
}
func (s *State) canPublish(o *Operation, t int64) error {
	i := o.Intent
	g := s.grant(o.Actor, i.Target)
	if !g.has("view") {
		return denied
	}
	if i.Target == "new" && g.singleGrant() {
		if !i.Single || i.Follow || i.Kind != "doc" || i.Root != g.Members[0] || len(i.Sources) != 1 || i.Sources[0] != i.Root {
			return denied
		}
	} else if !g.full() || i.Target != "new" && !g.complete() {
		return review
	}
	d := s.Dest[i.Target]
	if !i.Auto && g.Manual[i.Root].Denied {
		return review
	}
	if i.Target == "new" {
		if !g.has("create") || i.Auto || i.Expand || len(i.Remove) > 0 {
			return review
		}
		if i.Deadline < 0 || i.Duration < 0 || i.Duration > 315360000000 || i.Deadline > 0 && i.Duration > 0 || i.Deadline != 0 && i.Deadline <= t {
			return expired
		}
		if len(i.Sources) == 0 || i.Single && len(i.Sources) != 1 {
			return invalid
		}
	} else {
		if d == nil {
			return denied
		}
		if !d.active(t) && d.Status != "draft" {
			return expired
		}
		if sc := d.Scopes[i.Root]; sc != nil && i.Kind != "doc" && sc.Kind != i.Kind && !(sc.Kind == "doc" && i.Kind == "tree") {
			return review
		}
		if sc := d.Scopes[i.Root]; sc != nil && sc.Kind == "doc" && i.Kind == "tree" {
			if !i.Expand || i.Auto || !d.canExpand(i.Root) || !g.has("publish") || sc.Mode != "manual" && !g.has("sync") {
				return review
			}
		} else if i.Expand {
			return conflict
		}
		if i.Auto {
			sc := d.Scopes[i.Root]
			if sc == nil || sc.Kind != i.Kind || sc.Owner != o.Actor || sc.Mode == "manual" || d.fixed() || d.Status != "live" || len(i.Remove) > 0 {
				return review
			}
		}
		left := len(d.Pages)
		for _, k := range i.Sources {
			a := d.Pages[k]
			if a == nil {
				if !g.has("publish") {
					return review
				}
				left++
			} else if !g.has("update") || !g.allows(a.Doc) || !i.Auto && !g.manual(a.Doc) {
				return review
			}
		}
		for _, k := range i.Remove {
			if d.Pages[k] == nil || !g.allows(d.Pages[k].Doc) {
				return denied
			}
			if !g.has("update") || d.share() && !g.has("remove") || !d.share() && !g.has("withdraw") {
				return review
			}
			left--
		}
		if d.share() && (left == 0 && (!i.Terminate || !g.has("revoke")) || d.Single && left > 1) {
			return review
		}
	}
	return nil
}
func (s *State) approvedAuto(o *Operation, a Doc, old *Page, t int64) bool {
	i := o.Intent
	d := s.Dest[i.Target]
	sc := d.Scopes[i.Root]
	if old == nil && len(a.Assets) > 0 {
		return false
	}
	if old != nil {
		if len(old.Assets) != len(a.Assets) || a.Cover != old.Cover {
			return false
		}
		for i, approved := range old.Assets {
			incoming := a.Assets[i]
			if approved.InputHash == "" || incoming.InputHash != approved.InputHash || incoming.Hash != approved.Hash || incoming.Type != approved.Type || incoming.Name != approved.Name {
				return false
			}
		}
	}
	if o.Staged == 0 || t-o.Staged < 60000 || len(a.TableEvidence) > 0 || old != nil && len(old.TableEvidence) > 0 || d.Removed[a.Source] > 0 || s.Barriers[a.Source] > 0 || len(a.Refs) > 0 || old == nil && a.Cover != "" {
		return false
	}
	for _, class := range []string{"restriction", "path", "private"} {
		rule, ok := s.observer(a, class)
		if !ok {
			return false
		}
		f := s.Facts[key(a.Source, class)]
		if f.Rule != rule.ID || f.Epoch != rule.Epoch || f.Device != rule.Device {
			return false
		}
	}
	if old != nil {
		return old.Primary == sc.Root && old.Hold == "" && old.Approved && len(old.Refs) == 0 && slices.Equal(old.Ancestors, a.Ancestors) && sc.Baseline[a.Source] == old.Signature
	}
	f := s.Facts[key(a.Source, "path")]
	return f.Birth != "" && f.Birth == s.birthScope(f.Device, d.ID, sc.Root, a, t) && sc.Mode == "all" && f.Kind == "created" && f.Order == 1 && slices.Equal(a.Ancestors, f.Path) && f.Version > 0 && s.FirstSeenAfter(a.Source, sc.Started)
}
func (s *State) FirstSeenAfter(src string, t int64) bool {
	for _, ev := range s.Events {
		if ev.Source == src && ev.At <= t {
			return false
		}
	}
	return true
}
func applyPublish(s *State, o *Operation, n int64, admin, preview bool) (*Destination, error) {
	i := o.Intent
	if x := s.canPublish(o, n); x != nil {
		return nil, x
	}
	g := s.grant(o.Actor, i.Target)
	d := s.Dest[i.Target]
	fresh := i.Target == "new"
	if fresh {
		d = newDest("share")
		d.Created = n
		d.Status = "live"
		d.Name = "独立分享"
		d.Note = i.Name
		d.Single = i.Single
		d.Follow = i.Follow
		d.Password = i.Password
		d.Deadline = i.Deadline
		d.URL = s.Settings.Base + "s/" + s.Install[:8] + id() + "/"
	}
	if len(o.Docs) != len(i.Sources) {
		return nil, invalid
	}
	changed := false
	for j, doc := range o.Docs {
		if i.Kind == "book" && (len(doc.Ancestors) == 0 || doc.Ancestors[0] != i.Root) {
			return nil, review
		}
		if !i.Auto && !g.manual(doc) || doc.Source != i.Sources[j] || !doc.under(i.Root) || i.Kind == "doc" && doc.Source != i.Root || !g.allows(doc) || !s.currentPath(doc) || !s.permitted(doc) || d.excluded(doc) {
			return nil, review
		}
		old := d.Pages[doc.Source]
		if o.Intent.Auto && old == nil {
			// A scan position is not an authoritative custom tree order. Append
			// a proven new sibling without moving the author's current entries.
			doc.Order = 0
			for _, other := range d.Pages {
				if other.Parent == doc.Parent && other.Order >= doc.Order {
					if other.Order >= 1<<30 {
						return nil, review
					}
					doc.Order = other.Order + 1
				}
			}
		}
		if o.Intent.Auto && old != nil {
			doc.Order = old.Order
			doc.Parent = old.Parent
			doc.Summary = old.Summary
			doc.Tags = slices.Clone(old.Tags)
			doc.Cover = old.Cover
			doc.TitleFixed = old.TitleFixed
			if old.TitleFixed {
				doc.Title = old.Title
			}
		}
		if o.Intent.Auto && !preview && !s.approvedAuto(o, doc, old, n) {
			return nil, review
		}
		if old != nil && old.Hold != "" && !preview && !admin {
			return nil, review
		}
		if s.Barriers[doc.Source] > 0 && old == nil && !preview {
			for _, withdraw := range s.Ops {
				if withdraw.Action == "withdraw" && withdraw.State != "done" && slices.Contains(withdraw.Intent.Sources, doc.Source) {
					return nil, review
				}
			}
		}
		if s.Barriers[doc.Source] > 0 && old == nil && !preview && !admin {
			return nil, review
		}
		a := &Page{Doc: copyDoc(doc), Approved: d.Status == "live", Access: id(), Primary: i.Root, Roots: []string{i.Root}, First: d.First[doc.Source], Updated: n, Version: 1}
		if old != nil {
			a.Alias = old.Alias
			a.Old = old.Old
			a.Access = old.Access
			a.First = old.First
			a.Policy = old.Policy
			a.Pinned = old.Pinned
			a.ManualOrder = old.ManualOrder
			a.Override = old.Override
			a.Version = old.Version + 1
			a.Primary = old.Primary
			a.Roots = old.Roots
			if !slices.Contains(a.Roots, i.Root) && i.Kind != "doc" {
				a.Roots = append(a.Roots, i.Root)
			}
			if old.ManualOrder {
				a.Order = old.Order
			}
		}
		if a.Alias == "" {
			a.Alias = "read-" + digest([]string{s.Install, o.Actor, o.ID, doc.Source})[:10]
		}
		if a.First == 0 && d.Status == "live" {
			a.First = n
			d.First[a.Source] = n
		}
		a.Signature = signature(a.Doc)
		d.Pages[a.Source] = a
	}
	for _, doc := range o.Docs {
		a := d.Pages[doc.Source]
		for j := range a.Refs {
			r := &a.Refs[j]
			if target := d.Pages[r.Source]; target != nil && target.Hold == "" && (d.share() || target.Policy.visible(d.Policy)) && (r.Block == "" || slices.Contains(target.Blocks, r.Block) && target.Snippets[r.Block] != "") {
				r.Access = target.Access
				r.Signature = target.Signature
			} else if r.Required {
				return nil, review
			}
		}
	}
	for _, src := range i.Remove {
		removePage(d, src, n)
		changed = true
	}
	if !aliases(d) {
		return nil, &fault{409, "alias", "别名已占用，请换一个别名并重新预览。"}
	}
	if i.Expand {
		d.expand(i.Root, n)
	}
	if len(o.Docs) > 0 && d.Scopes[i.Root] == nil && (i.Kind != "doc" || d.Pages[i.Root] != nil && d.Pages[i.Root].Primary == i.Root) {
		d.Scopes[i.Root] = &Scope{Kind: i.Kind, Root: i.Root, Mode: "manual", Epoch: 1}
	}
	for _, doc := range o.Docs {
		a := d.Pages[doc.Source]
		if a.Version == 1 || a.Updated == n {
			changed = true
		}
		for _, sc := range d.Scopes {
			if sc.Root == a.Primary && sc.Baseline != nil {
				sc.Baseline[a.Source] = a.Signature
			}
		}
		s.event(n, o.Actor, d.ID, "publish", a.Source, "done", a.Version)
	}
	if changed {
		d.Revision++
	}
	cascade(d)
	if fresh {
		readable := false
		for _, p := range d.Pages {
			if p.Hold == "" && p.Approved {
				readable = true
			}
		}
		if !readable {
			return nil, invalid
		}
		s.Dest[d.ID] = d
	}
	o.Target = d.ID
	o.Published = map[string]string{}
	for _, src := range i.Sources {
		if a := d.Pages[src]; a != nil {
			o.Published[src] = a.Access
		}
	}
	o.State = "done"
	if !changed {
		o.State = "unchanged"
	}
	return d, nil
}
func (e *Engine) publishing(p Principal, r Request) (any, error) {
	if !keyRE.MatchString(r.ID) {
		return nil, invalid
	}
	v, t, x := e.read()
	if x != nil {
		return nil, x
	}
	actor := p.ID
	if p.ID == "author" && r.Actor != "" {
		actor = r.Actor
	}
	k := key(actor, r.ID)
	existing := v.S.Ops[k]
	if existing != nil && p.ID != "author" && !canSeeOperation(v.S, p.ID, existing) {
		return nil, denied
	}
	if r.Action == "query" {
		if existing == nil {
			return nil, denied
		}
		out, err := e.operationView(v, p, existing, t)
		return guarded{v, p.Until, out}, err
	}
	if r.Action == "begin" || r.Action == "group" {
		i := r.Intent
		if existing != nil {
			if existing.Input != commandInput(r) {
				return nil, conflict
			}
			out, err := e.operationView(v, p, existing, t)
			return guarded{v, p.Until, out}, err
		}
		if r.Action == "begin" {
			if len(i.Sources)+len(i.Remove) == 0 || len(i.Sources)+len(i.Remove) > 2000 || !keyRE.MatchString(i.Root) || !slices.Contains([]string{"doc", "tree", "book"}, i.Kind) {
				return nil, invalid
			}
			seen := map[string]bool{}
			for _, src := range append(slices.Clone(i.Sources), i.Remove...) {
				if !keyRE.MatchString(src) || seen[src] {
					return nil, invalid
				}
				seen[src] = true
			}
			if i.Password != "" {
				if len(i.Password) < 6 || i.Target != "new" {
					return nil, invalid
				}
				i.Password, x = e.auth.password(i.Password, "", false)
				if x != nil {
					return nil, x
				}
			}
		}
		op := &Operation{Actor: actor, ID: r.ID, Action: r.Action, State: "ready", Input: commandInput(r), Intent: i, Target: i.Target, Created: t, Until: t + 1800000, Confirm: id()}
		if r.Action == "group" {
			op.State = "group"
			op.Children = r.Children
			op.Intent = Intent{}
			op.Target = ""
		}
		x = e.write(Change{Actor: actor, Action: "begin", Op: r.ID, Apply: func(s *State, n int64) error {
			if p.check(s, n) != nil || actor != p.ID || s.Ops[k] != nil || r.Permit != "" && !e.validPermit(s, p, r, n) {
				return conflict
			}
			if op.State == "group" {
				if len(r.Children) < 1 || len(r.Children) > 128 {
					return invalid
				}
				seen := map[string]bool{}
				for _, child := range r.Children {
					if seen[child] {
						return invalid
					}
					seen[child] = true
					if !keyRE.MatchString(child) || child == r.ID || s.Ops[key(actor, child)] != nil {
						return invalid
					}
				}
			} else {
				if i.Parent != "" {
					parent := s.Ops[key(actor, i.Parent)]
					if parent == nil || parent.State != "group" || !slices.Contains(parent.Children, r.ID) {
						return conflict
					}
				}
				if x := s.canPublish(op, n); x != nil {
					return x
				}
				op.GrantEpoch = s.grant(p.ID, i.Target).Epoch
				op.Base = baseline(s, op)
			}
			s.Ops[k] = op
			return nil
		}})
	} else if r.Action == "cancel" {
		x = e.write(Change{Actor: actor, Action: "cancel", Op: r.ID, Apply: func(s *State, n int64) error {
			if p.check(s, n) != nil {
				return authFailed
			}
			o := s.Ops[k]
			if o == nil {
				o = &Operation{Actor: actor, ID: r.ID, Action: "cancel", State: "ready", Created: n}
				s.Ops[k] = o
			}
			if o.State == "ready" || o.State == "review" {
				o.State = "cancelled"
				o.Confirm = ""
				o.Docs = nil
				o.Effective = n
			}
			return nil
		}})
	} else {
		if existing == nil || existing.Action != "begin" {
			return nil, denied
		}
		if existing.State != "ready" && existing.State != "review" {
			out, err := e.operationView(v, p, existing, t)
			return guarded{v, p.Until, out}, err
		}
		if !same(existing.Confirm, r.Confirm) || t >= existing.Until || !validBase(v.S, existing) {
			return nil, conflict
		}
		if r.Action == "stage" {
			if existing.State != "ready" || len(r.Docs) != len(existing.Intent.Sources) || actor != p.ID {
				return nil, conflict
			}
			docs := make([]Doc, len(r.Docs))
			for j, m := range r.Docs {
				if m.Source != existing.Intent.Sources[j] {
					return nil, invalid
				}
				docs[j], x = e.prepare(actor, r.ID, m)
				if x != nil {
					return nil, x
				}
			}
			x = e.write(Change{Actor: actor, Action: "stage", Op: r.ID, Apply: func(s *State, n int64) error {
				o := s.Ops[k]
				if p.check(s, n) != nil || o == nil || o.State != "ready" || !validBase(s, o) || n >= o.Until {
					return conflict
				}
				for j, m := range r.Docs {
					if err := mergeReview(s.Dest[o.Intent.Target], o.Intent, m, &docs[j]); err != nil {
						return err
					}
				}
				if err := appendNewSiblings(s.Dest[o.Intent.Target], o.Intent, r.Docs, docs); err != nil {
					return err
				}
				o.Docs = docs
				o.State = "review"
				o.Staged = n
				o.Confirm = id()
				o.Stage = stageStamp(s, o)
				projected := copyState(s)
				_, x := applyPublish(projected, projected.Ops[k], n, p.ID == "author", true)
				return x
			}})
		} else if r.Action == "commit" {
			if existing.Intent.Auto && p.ID != existing.Actor {
				return nil, review
			}
			if existing.State != "review" || stageStamp(v.S, existing) != existing.Stage {
				return nil, conflict
			}
			var op *Operation
			var d *Destination
			old := v.S.Dest[existing.Intent.Target]
			x = e.write(Change{Actor: actor, Op: r.ID, Action: "commit", Target: existing.Intent.Target, Apply: func(s *State, n int64) error {
				op = s.Ops[k]
				if op == nil || op.State != "review" || !same(op.Confirm, r.Confirm) || n >= op.Until || !validBase(s, op) || stageStamp(s, op) != op.Stage || p.check(s, n) != nil {
					return conflict
				}
				if dv := s.Devices[actor]; dv != nil && (dv.Status != "active" || dv.Until <= n) {
					return authFailed
				}
				previous := map[string]*Page{}
				if old := s.Dest[op.Intent.Target]; old != nil {
					for _, doc := range op.Docs {
						previous[doc.Source] = old.Pages[doc.Source]
					}
				}
				for _, doc := range op.Docs {
					if !e.intact(doc) {
						return invalid
					}
				}
				var err error
				events := len(s.Events)
				d, err = applyPublish(s, op, n, p.ID == "author", false)
				if err != nil {
					return err
				}
				for src, prev := range previous {
					a := d.Pages[src]
					if prev != nil && signature(prev.Doc) == a.Signature && prev.Hold == "" && slices.Equal(prev.Refs, a.Refs) && slices.Equal(prev.Roots, a.Roots) {
						// An explicitly rechecked source can have a different local
						// revision even if no public byte or membership changed.
						prev.Stamp = a.Stamp
						prev.SourceBodyMark, prev.Selections = a.SourceBodyMark, a.Selections
						prev.SourceTitleMark, prev.SourceOrderMark = a.SourceTitleMark, a.SourceOrderMark
						d.Pages[src] = prev
						if sc := d.Scopes[prev.Primary]; sc != nil && sc.Baseline != nil {
							sc.Baseline[src] = prev.Signature
						}
						s.Events = append(s.Events[:events], slices.DeleteFunc(s.Events[events:], func(ev Event) bool { return ev.Source == src })...)
					}
				}
				if len(s.Events) == events && len(op.Intent.Remove) == 0 && !op.Intent.Expand {
					op.State = "unchanged"
					d.Revision--
				}
				for _, req := range s.Ops {
					if req.State == "requested" && len(req.Intent.Sources) == 1 && slices.Contains(op.Intent.Sources, req.Intent.Sources[0]) {
						req.State = "done"
						req.Effective = n
					}
				}
				op.Confirm = ""
				op.Docs = nil
				return nil
			}, Final: func(s *State, n int64, stops map[string]Barrier) error {
				if p.check(s, n) != nil || n >= op.Until || old != nil && old.Deadline > 0 && old.Deadline <= n {
					return expired
				}
				for _, b := range stops {
					if b.Kind == "all" || b.Kind == "destination" && b.Target == d.ID || b.Kind == "device" && (b.Actor == actor || b.Actor == "*") || b.Kind == "grant" && b.Actor == actor && b.Target == op.Intent.Target || b.Kind == "scope" && op.Intent.Auto && b.Target == d.ID && b.Source == op.Intent.Root {
						return conflict
					}
					for _, doc := range existing.Docs {
						if b.Kind == "manualScope" && b.Actor == actor && b.Target == d.ID && !op.Intent.Auto && doc.under(b.Source) || (b.Kind == "withdraw" || b.Kind == "withdrawSync") && doc.Source == b.Source || b.Kind == "fact" && doc.under(b.Source) || b.Kind == "member" && b.Target == d.ID && doc.Source == b.Source {
							return conflict
						}
					}
				}
				if op.Intent.Target == "new" {
					if op.Intent.Deadline != 0 && op.Intent.Deadline <= n {
						return expired
					}
					if op.Intent.Duration > 0 {
						d.Deadline = n + op.Intent.Duration
					}
					d.Created = n
				}
				op.Effective = n
				return nil
			}})
		} else {
			return nil, invalid
		}
	}
	if x != nil {
		return nil, x
	}
	v, t, x = e.read()
	if x != nil {
		return nil, x
	}
	if p.check(v.S, t) != nil {
		return nil, authFailed
	}
	o := v.S.Ops[k]
	if o == nil {
		return nil, locked
	}
	if o.State != "ready" {
		os.RemoveAll(e.stageDir(actor, r.ID))
	}
	out, err := e.operationView(v, p, o, t)
	return guarded{v, p.Until, out}, err
}
func (e *Engine) operationView(v View, p Principal, o *Operation, t int64) (M, error) {
	s := v.S
	if p.ID != "author" && (v.grantBlocked(p.ID, o.Intent.Target) || v.grantBlocked(p.ID, o.Target)) {
		return nil, denied
	}
	if p.ID != "author" && !canSeeOperation(s, p.ID, o) {
		return nil, denied
	}
	out := result(s, o, t)
	if o.State == "group" {
		var children []M
		for _, id := range o.Children {
			c := s.Ops[key(o.Actor, id)]
			if c != nil && c.Intent.Parent == o.ID && (p.ID == "author" || canSeeOperation(s, p.ID, c)) {
				if c.Action == "begin" {
					view, err := e.operationView(v, p, c, t)
					if err == nil {
						delete(view, "Pages")
						delete(view, "Confirm")
						children = append(children, view)
					}
				}
			}
		}
		out["Children"] = children
	}
	if o.State == "ready" || o.State == "review" {
		delete(out, "URL")
		out["Available"] = false
		if !validBase(s, o) || t >= o.Until || !canSeeOperation(s, o.Actor, o) && o.Actor != "author" {
			out["State"] = "conflict"
			return out, nil
		}
		out["Confirm"] = o.Confirm
		out["Until"] = o.Until
		if o.State == "review" {
			if stageStamp(s, o) != o.Stage {
				return nil, conflict
			}
			projected := copyState(s)
			d, err := applyPublish(projected, projected.Ops[key(o.Actor, o.ID)], t, p.ID == "author", true)
			if err != nil {
				return nil, err
			}
			var list []M
			for _, a := range d.Pages {
				if !slices.Contains(o.Intent.Sources, a.Source) {
					continue
				}
				if v.blocked(d, a) || !e.intact(a.Doc) {
					return nil, conflict
				}
				a.Approved = true
			}
			d = previewProjection(v, d)
			for _, src := range o.Intent.Sources {
				a := d.Pages[src]
				if a == nil {
					return nil, conflict
				}
				entry := M{"Relationships": relationshipPreview(d, a, s.Dest[o.Intent.Target]), "Change": "新增", "Order": a.Order, "ManualOrder": a.ManualOrder, "TableCount": len(a.TableEvidence), "Title": a.title(), "Source": src, "Version": a.Version, "Alias": a.Alias, "Assets": assetNames(a), "References": len(a.Refs), "Summary": a.Summary, "Tags": a.Tags, "Cover": a.Cover, "Parent": a.Parent, "Review": s.Barriers[src] > 0, "Preview": e.preview(d, a)}
				if old := s.Dest[o.Intent.Target]; old != nil && old.Pages[src] != nil {
					prev := old.Pages[src]
					entry["Change"] = "更新"
					if prev.Order != a.Order {
						entry["Change"] = "调整顺序"
					}
					if signature(prev.Doc) == a.Signature && prev.Hold == "" && slices.Equal(prev.Refs, a.Refs) && slices.Equal(prev.Roots, a.Roots) {
						entry["Change"] = "无变化"
						entry["Version"] = prev.Version
					}
					if prev.Parent != a.Parent || !slices.Equal(prev.Ancestors, a.Ancestors) {
						entry["Change"] = "移动"
					}
					if prev.Hold != "" {
						entry["Review"] = true
						entry["Hold"] = prev.Hold
					}
					if prev.Hold == "" && !v.blocked(old, prev) {
						entry["Before"] = e.preview(previewProjection(v, old), prev)
					}
					entry["PreviousFiles"] = assetNames(prev)
					entry["FileChanges"] = fileDifference(prev, a)
					entry["BodyChanged"] = prev.Body != a.Body
					entry["Review"] = prev.Hold != ""
				}
				list = append(list, entry)
			}
			out["Pages"] = list
			out["Remove"] = o.Intent.Remove
			out["Expand"] = o.Intent.Expand
			out["Terminate"] = o.Intent.Terminate
			out["Protected"] = d.Password != ""
			out["Duration"] = o.Intent.Duration
			out["Deadline"] = d.Deadline
			out["Follow"] = d.Follow
		}
	}
	if d := s.Dest[o.Target]; d != nil {
		if v.blocked(d, nil) {
			delete(out, "URL")
			out["Available"] = false
		}
		for _, k := range o.Intent.Sources {
			if a := d.Pages[k]; a != nil && v.blocked(d, a) {
				delete(out, "URL")
				out["Available"] = false
			}
		}
	}
	return out, nil
}
func canSeeOperation(s *State, actor string, o *Operation) bool {
	if o.Actor != actor {
		return false
	}
	if o.Action == "group" || o.Action == "cancel" {
		return true
	}
	if o.Action == "begin" && o.Intent.Target == "new" {
		g := s.grant(actor, "new")
		return (g.full() || g.singleGrant() && len(o.Intent.Sources) == 1 && o.Intent.Sources[0] == g.Members[0]) && g.has("create") && (o.State == "ready" || o.State == "review" || o.GrantEpoch == g.Epoch)
	}
	return s.grant(actor, o.Target).complete()
}
func assetNames(p *Page) []string {
	var r []string
	for _, a := range p.Assets {
		r = append(r, strings.Join([]string{a.Name, a.Type, assetFingerprint(a)}, " · "))
	}
	return r
}
