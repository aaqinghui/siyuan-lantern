package main

import (
	"slices"
	"strings"
	"time"
)

type Request struct {
	Issues                                                                                                                                                                  []CheckIssue `json:",omitempty"`
	Scope                                                                                                                                                                   string       `json:",omitempty"`
	Authorize                                                                                                                                                               bool
	Permit                                                                                                                                                                  string
	Action, ID, Target, Source, Actor, Confirm, Proof, Password, Reauth, URL, Name, Kind, Note, Root, Mode, Owner, Alias, Intro, Icon, Color, Home, Code, Challenge, Backup string
	Sources, Selected, Children                                                                                                                                             []string
	Revision, Deadline, Order, Epoch                                                                                                                                        int64
	Position                                                                                                                                                                int
	Keep, Reuse, Terminate, Extend, Follow, Approved, Pin, NoPassword                                                                                                       bool
	Grant                                                                                                                                                                   Grant
	Observer                                                                                                                                                                Observer
	Settings                                                                                                                                                                Settings
	Policy                                                                                                                                                                  Policy
	Intent                                                                                                                                                                  Intent
	Docs                                                                                                                                                                    []Material
}

func removePage(d *Destination, k string, t int64) {
	if d.Pages[k] == nil {
		return
	}
	delete(d.Pages, k)
	d.Removed[k]++
	if d.Home == k {
		d.Home = ""
	}
	if d.share() && len(d.Pages) == 0 {
		d.Status = "revoked"
		d.Session++
		d.pause()
	}
	d.Revision++
	cascade(d)
}
func cascade(d *Destination) {
	for {
		changed := false
		for _, p := range d.Pages {
			if p.Hold != "" {
				continue
			}
			for _, r := range p.Refs {
				if r.Required && !refOK(d, r) {
					p.Hold = "依赖待复核"
					changed = true
					break
				}
			}
		}
		if !changed {
			return
		}
	}
}
func refOK(d *Destination, r Reference) bool {
	p := d.Pages[r.Source]
	return p != nil && p.Hold == "" && p.Approved && p.Access == r.Access && p.Signature == r.Signature && (r.Block == "" || slices.Contains(p.Blocks, r.Block) && p.Snippets[r.Block] != "") && (d.share() || p.Policy.visible(d.Policy))
}
func aliases(d *Destination) bool {
	seen := map[string]bool{}
	for _, p := range d.Pages {
		for _, v := range append(slices.Clone(p.Old), p.Alias) {
			if !aliasRE.MatchString(v) || seen[v] {
				return false
			}
			seen[v] = true
		}
	}
	return true
}
func commandInput(r Request) string {
	r.Reauth = ""
	r.Permit = ""
	r.Authorize = false
	return digest(r)
}
func (s *State) canChange(p Principal, r Request, t int64) error {
	if err := p.check(s, t); err != nil {
		return err
	}
	d := s.Dest[r.Target]
	if p.ID != "author" {
		g := s.grant(p.ID, r.Target)
		if d == nil || !g.has("view") {
			return denied
		}
		if !g.full() {
			return review
		}
		right := map[string]string{"remove": "remove", "protect": "protect", "revoke": "revoke", "sync": "sync"}[r.Action]
		if r.Action == "remove" && !d.share() {
			right = "withdraw"
		}
		if !g.has(right) || right == "" || !g.complete() {
			return review
		}
		if r.Action == "sync" && (!g.has("update") || r.Mode != "manual" && r.Owner != p.ID) {
			return review
		}
		if !d.active(t) {
			return expired
		}
	}
	switch r.Action {
	case "settings", "manualScope", "grant", "device", "observeRule", "site", "withdraw", "reset", "requireSource":
		if p.ID != "author" {
			return denied
		}
		return nil
	}
	if d == nil {
		return denied
	}
	if d.Revision != r.Revision {
		return conflict
	}
	if d.share() && !d.active(t) && !(d.Status == "held" && (r.Action == "reopen" || r.Action == "protect") && (d.Deadline == 0 || d.Deadline > t)) {
		return expired
	}
	g := s.grant(p.ID, d.ID)
	switch r.Action {
	case "remove":
		if len(r.Sources) == 0 {
			return invalid
		}
		found := map[string]bool{}
		for _, k := range r.Sources {
			page := d.Pages[k]
			if page == nil || !g.allows(page.Doc) {
				return denied
			}
			found[k] = true
		}
		if d.share() && len(found) == len(d.Pages) && (!g.has("revoke") || !r.Terminate) {
			return review
		}
	case "protect":
		if !d.share() || r.Deadline < 0 || d.NeedsPassword && r.NoPassword {
			return invalid
		}
		if r.Mode == "deadline" {
			if r.Deadline != 0 && r.Deadline <= t && (!r.Terminate || !g.has("revoke")) {
				return review
			}
			if d.Deadline != 0 && (r.Deadline == 0 || r.Deadline > d.Deadline) && !r.Extend {
				return review
			}
		} else if r.Mode != "password" || r.NoPassword && !r.Extend || !r.NoPassword && len(r.Password) < 6 {
			return invalid
		}
	case "revoke":
		if !d.share() || !r.Terminate {
			return review
		}
	case "expandScope":
		if p.ID != "author" || !r.Approved || !d.canExpand(r.Root) {
			return review
		}
	case "sync":
		if p.ID != "author" && d.Scopes[r.Root] != nil && d.Scopes[r.Root].Owner != "" && d.Scopes[r.Root].Owner != p.ID {
			return review
		}
		if d.Status != "live" || d.fixed() || d.Scopes[r.Root] == nil || (r.Mode == "all" && (d.Scopes[r.Root].Kind == "doc" || d.Single)) || !slices.Contains([]string{"manual", "members", "all"}, r.Mode) {
			return invalid
		}
	case "stop", "delete", "activate", "restoreSite", "purge", "editSite", "exclude", "dropScope":
		if d.share() {
			return invalid
		}
	}
	return nil
}
func (e *Engine) command(p Principal, r Request) (any, error) {
	if !keyRE.MatchString(r.ID) {
		return nil, invalid
	}
	v, n, x := e.read()
	if x != nil {
		return nil, x
	}
	s := v.S
	opKey := key(p.ID, r.ID)
	input := commandInput(r)
	if old := s.Ops[opKey]; old != nil {
		if p.ID != "author" && !s.grant(p.ID, old.Target).complete() {
			return nil, denied
		}
		if old.Input != input {
			return nil, conflict
		}
		out, err := e.operationView(v, p, old, n)
		if err != nil {
			return nil, err
		}
		return out, nil
	}
	if x = s.canChange(p, r, n); x != nil {
		return nil, x
	}
	var password string
	if r.Action == "protect" && r.Mode == "password" && !r.NoPassword {
		password, x = e.auth.password(r.Password, "", true)
		if x != nil {
			return nil, x
		}
	}
	if r.Action == "reset" {
		if len(r.Password) < 12 {
			return nil, invalid
		}
		password, x = e.auth.password(r.Password, "", true)
		if x != nil {
			return nil, x
		}
	}
	if r.Action == "site" || r.Action == "editSite" {
		if r.URL == "" {
			r.URL = s.Settings.Base + "site-" + id()[:8] + "/"
		}
		r.URL, x = canonical(r.URL)
		if x != nil {
			return nil, x
		}
		if rootOf(r.URL) != s.Settings.Base && (s.Dest[r.Target] == nil || s.Dest[r.Target].URL != r.URL) && !e.verified(p, r.URL, r.Challenge, n) {
			return nil, &fault{409, "domain", "请先在新域名完成入口验证。"}
		}
	}
	stop := ""
	b := Barrier{Target: r.Target, Actor: p.ID, Operation: r.ID}
	switch r.Action {
	case "withdraw":
		if !r.Terminate || !keyRE.MatchString(r.Source) || r.Mode != "" && r.Mode != "syncOnly" {
			return nil, invalid
		}
		b.Kind = "withdraw"
		if r.Mode == "syncOnly" {
			b.Kind = "withdrawSync"
		}
		b.Source = r.Source
	case "stop", "delete", "revoke", "protect", "editSite", "exclude", "dropScope", "article":
		b.Kind = "destination"
	case "remove":
		b.Kind = "destination"
		if len(r.Sources) == 1 {
			b.Kind = "member"
			b.Source = r.Sources[0]
		}
	case "device", "grant", "manualScope":
		b.Kind = r.Action
		b.Source = r.Root
		b.Actor = r.Actor
	case "sync", "expandScope":
		b.Kind = "scope"
		b.Source = r.Root
	}
	if b.Kind != "" {
		stop, x = e.stop(b, func(s *State, t int64) error {
			if s.Ops[opKey] != nil {
				return conflict
			}
			return s.canChange(p, r, t)
		})
		if x != nil {
			return nil, x
		}
	}
	var outcome *Operation
	var recovery string
	oldDeadline := int64(0)
	if d := s.Dest[r.Target]; d != nil {
		oldDeadline = d.Deadline
	}
	err := e.write(Change{Actor: p.ID, Op: r.ID, Action: r.Action, Stop: stop, Target: r.Target, Apply: func(s *State, t int64) error {
		if s.Ops[opKey] != nil || r.Permit != "" && !e.validPermit(s, p, r, t) {
			return conflict
		}
		if x := s.canChange(p, r, t); x != nil {
			return x
		}
		o := &Operation{ID: r.ID, Actor: p.ID, Action: r.Action, Input: input, State: "done", Target: r.Target, Created: t, Effective: t}
		outcome = o
		d := s.Dest[r.Target]
		switch r.Action {
		case "reset":
			recovery = id() + id()
			s.Auth.Recovery = sum([]byte(recovery))
			s.Auth.Login = password
			s.Auth.Generation++
			s.Auth.Trusted = nil
		case "settings":
			cfg := r.Settings
			if len(cfg.Name) > 160 || strings.TrimSpace(cfg.Name) == "" || cfg.Retention < 1 || cfg.Retention > 3650 || (!e.NoBackup && (cfg.Keep < 1 || cfg.Keep > 90)) || (e.NoBackup && (cfg.Keep != 0 || cfg.AutoBackup)) || cfg.Days < 1 || cfg.Days > 3650 {
				return invalid
			}
			if _, x := time.LoadLocation(cfg.Zone); x != nil || cfg.Zone == "" {
				return invalid
			}
			cfg.Base = s.Settings.Base
			s.Settings = cfg
		case "manualScope":
			dev := s.Devices[r.Actor]
			if d == nil || dev == nil || dev.Status != "active" || d.Scopes[r.Root] == nil {
				return denied
			}
			g := dev.Grants[r.Target]
			if !g.complete() {
				return review
			}
			if g.Manual == nil {
				g.Manual = map[string]ManualGrant{}
			}
			old := g.Manual[r.Root]
			if old.Epoch != r.Epoch {
				return conflict
			}
			g.Manual[r.Root] = ManualGrant{Epoch: old.Epoch + 1, Denied: !r.Approved}
			dev.Grants[r.Target] = g
		case "grant", "device":
			dev := s.Devices[r.Actor]
			if dev == nil || dev.Status == "revoked" {
				return denied
			}
			if r.Action == "device" {
				switch r.Mode {
				case "active":
					if dev.Proof == "" || dev.Status == "pending" && (dev.Code != strings.ToUpper(r.Code) || t >= dev.Until) || dev.Status != "pending" && dev.Status != "paused" {
						return denied
					}
					if r.Approved {
						if dev.Status != "pending" || dev.Requested == "" || r.Source != dev.Requested || !documentID.MatchString(r.Source) {
							return denied
						}
						dev.Grants["new"] = singleGrant(r.Source, 1)
					}
					dev.Until = t + 24*3600000
					dev.Code = ""
				case "revoked", "paused":
					dev.Generation++
					if r.Mode == "revoked" {
						dev.Proof = ""
					}
				default:
					return invalid
				}
				dev.Status = r.Mode
			} else {
				if dev.Status != "active" || d == nil && r.Target != "new" {
					return denied
				}
				g := r.Grant
				if r.Approved && (r.Target != "new" || !g.singleGrant() || g.Members[0] != dev.Requested || dev.RequestedAt != r.Revision) {
					return conflict
				}
				if r.Target == "new" && len(g.Members) > 0 && !g.singleGrant() {
					return invalid
				}
				g.Manual = dev.Grants[r.Target].Manual
				g.Epoch = dev.Grants[r.Target].Epoch + 1
				if r.Epoch != g.Epoch-1 {
					return conflict
				}
				dev.Grants[r.Target] = g
			}
		case "observeRule":
			rule := r.Observer
			if rule.ID == "" {
				rule.ID = id()
			}
			if !keyRE.MatchString(rule.ID) || !keyRE.MatchString(rule.Root) || !slices.Contains([]string{"path", "restriction", "private"}, rule.Class) {
				return invalid
			}
			old := s.Observers[rule.ID]
			if rule.Epoch != old.Epoch {
				return conflict
			}
			if rule.Device != "" {
				if dev := s.Devices[rule.Device]; dev == nil || dev.Status != "active" {
					return denied
				}
			}
			rule.Epoch++
			s.Observers[rule.ID] = rule
		case "site", "editSite":
			if strings.TrimSpace(r.Name) == "" || len(r.Name) > 160 || len(r.Intro) > 1024 || len(r.Icon) > 32 || !r.Policy.valid() {
				return invalid
			}
			if r.Action == "site" {
				if !slices.Contains([]string{"wiki", "blog", "manual"}, r.Kind) {
					return invalid
				}
				d = newDest(r.Kind)
				d.Created = t
				s.Dest[d.ID] = d
				o.Target = d.ID
			} else if d.Status == "bin" || d.Status == "cleaning" {
				return invalid
			}
			if x := s.route(r.URL, d.ID, r.Reuse); x != nil {
				return x
			}
			if d.URL != r.URL && d.URL != "" {
				s.Retired[d.URL] = true
				if r.Keep {
					d.Redirects = append(d.Redirects, d.URL)
				} else {
					d.Redirects = nil
				}
				d.Redirects = slices.DeleteFunc(d.Redirects, func(u string) bool { return u == r.URL })
			}
			d.URL = r.URL
			d.Name = r.Name
			d.Intro = r.Intro
			d.Note = r.Note
			d.Home = r.Home
			if r.Color != "" {
				d.Color = r.Color
			}
			if r.Icon != "" {
				d.Icon = r.Icon
			}
			if r.Policy.Discover != "" {
				d.Policy = r.Policy
			}
			d.Revision++
			d.Epoch++
			cascade(d)
		case "activate":
			if d.Status != "stopped" && d.Status != "draft" {
				return invalid
			}
			if x := s.route(d.URL, d.ID, true); x != nil {
				return x
			}
			for _, k := range r.Selected {
				page := d.Pages[k]
				if page == nil || page.Hold != "" || d.excluded(page.Doc) || !s.permitted(page.Doc) || !e.intact(page.Doc) {
					return conflict
				}
			}
			for k, page := range d.Pages {
				page.Approved = slices.Contains(r.Selected, k)
				if page.Approved && page.First == 0 {
					page.First = t
					d.First[k] = t
				}
			}
			d.Status = "live"
			d.Epoch++
			d.Revision++
			cascade(d)
		case "stop", "delete", "restoreSite", "purge":
			switch r.Action {
			case "delete":
				if d.Status == "bin" || d.Status == "cleaning" {
					return invalid
				}
				d.Status = "bin"
				d.Deleted = t
				d.CleanAt = t + int64(s.Settings.Retention)*86400000
			case "stop":
				if d.Status != "live" {
					return invalid
				}
				d.Status = "stopped"
			case "restoreSite":
				if d.Status != "bin" || t >= d.CleanAt {
					return invalid
				}
				d.Status = "stopped"
				d.CleanAt = 0
				d.Deleted = 0
			case "purge":
				if !r.Terminate || d.Status != "bin" && d.Status != "cleaning" {
					return review
				}
				if x := e.cleanSite(s, d, t); x != nil {
					d.Status = "cleaning"
					o.State = "cleanup_failed"
				} else {
					s.Retired[d.URL] = true
					for _, u := range d.Redirects {
						s.Retired[u] = true
					}
					delete(s.Dest, d.ID)
					for _, dev := range s.Devices {
						delete(dev.Grants, d.ID)
					}
				}
			}
			d.pause()
			d.Revision++
			d.Epoch++
		case "article":
			a := d.Pages[r.Source]
			if a == nil || !r.Policy.valid() || !aliasRE.MatchString(r.Alias) {
				return invalid
			}
			if r.Alias != a.Alias {
				if r.Keep {
					a.Old = append(a.Old, a.Alias)
				} else {
					a.Old = nil
				}
				a.Alias = r.Alias
			}
			a.Override = r.Name
			a.Order = r.Position
			a.ManualOrder = r.Mode != "sourceOrder"
			a.Policy = r.Policy
			a.Pinned = r.Pin
			a.Approved = r.Approved
			if d.share() {
				a.Approved = true
			}
			if a.Approved && a.First == 0 && d.Status == "live" {
				a.First = t
				d.First[a.Source] = t
			}
			if !aliases(d) {
				return conflict
			}
			d.Revision++
			d.Epoch++
			cascade(d)
		case "exclude", "dropScope":
			if r.Action == "exclude" {
				d.Exclude = r.Sources
			} else {
				delete(d.Scopes, r.Root)
			}
			for k, a := range d.Pages {
				if r.Action == "dropScope" {
					a.Roots = slices.DeleteFunc(a.Roots, func(v string) bool { return v == r.Root })
				}
				if len(a.Roots) > 0 && !slices.Contains(a.Roots, a.Primary) {
					a.Primary = a.Roots[0]
				}
				if d.excluded(a.Doc) || len(a.Roots) == 0 {
					removePage(d, k, t)
				}
			}
			d.Revision++
			d.Epoch++
		case "expandScope":
			d.expand(r.Root, t)
			d.Revision++
		case "sync":
			sc := d.Scopes[r.Root]
			if r.Mode != "manual" {
				g := s.grant(r.Owner, d.ID)
				if !g.complete() || !g.has("update") || r.Mode == "all" && !g.has("publish") {
					return review
				}
			}
			sc.Mode = r.Mode
			sc.Owner = r.Owner
			sc.Epoch++
			sc.Started = t
			sc.Baseline = map[string]string{}
			for k, a := range d.Pages {
				if a.Primary == r.Root {
					sc.Baseline[k] = a.Signature
				}
			}
			d.Revision++
		case "shareSettings":
			if !d.share() {
				return invalid
			}
			if !d.Follow && r.Follow {
				for _, a := range d.Pages {
					if !s.permitted(a.Doc) {
						return conflict
					}
				}
			}
			d.Note = r.Note
			d.Home = r.Home
			d.Follow = r.Follow
			d.pause()
			d.Epoch++
			d.Revision++
		case "remove":
			for _, k := range r.Sources {
				removePage(d, k, t)
			}
		case "revoke":
			d.Status = "revoked"
			d.Session++
			d.pause()
			d.Revision++
			d.Epoch++
		case "protect":
			if r.Mode == "password" {
				d.Password = password
				d.NeedsPassword = false
				d.Session++
			} else {
				if r.Deadline != 0 && (d.Deadline == 0 || r.Deadline < d.Deadline) {
					d.Session++
				}
				d.Deadline = r.Deadline
				if d.Deadline != 0 && d.Deadline <= t {
					d.Status = "expired"
					d.pause()
				}
			}
			d.Revision++
			d.Epoch++
		case "reopen":
			if !d.share() || d.Status != "held" || d.NeedsPassword || len(d.Pages) == 0 {
				return invalid
			}
			for _, a := range d.Pages {
				if a.Hold == "" && !e.intact(a.Doc) {
					return invalid
				}
			}
			d.Status = "live"
			d.Revision++
			d.Epoch++
		case "withdraw":
			s.Barriers[r.Source]++
			o.Result = r.Mode
			for _, dest := range s.Dest {
				if r.Mode == "syncOnly" && dest.fixed() {
					if dest.Pages[r.Source] != nil && dest.active(t) {
						o.Effects = append(o.Effects, dest.ID+" · 固定快照仍按原保护开放")
					}
					continue
				}
				if dest.Pages[r.Source] != nil {
					removePage(dest, r.Source, t)
					effect := "已关闭"
					if dest.share() {
						if len(dest.Pages) == 0 {
							effect = "整链已撤销"
						} else {
							effect = "仅移除该篇，保留其他成员"
						}
					}
					o.Effects = append(o.Effects, dest.ID+" · "+effect)
					for _, a := range dest.Pages {
						if a.Hold != "" && slices.ContainsFunc(a.Refs, func(ref Reference) bool { return ref.Source == r.Source && ref.Required }) {
							o.Effects = append(o.Effects, dest.ID+" · 依赖待复核")
							o.State = "pending_review"
						}
					}
				}
			}
			for _, op := range s.Ops {
				if (op.State == "review" || op.State == "ready") && slices.Contains(op.Intent.Sources, r.Source) {
					op.State = "blocked"
					op.Confirm = ""
					op.Docs = nil
					o.Effects = append(o.Effects, op.ID+" · 已阻止发布")
				}
			}
			o.Intent.Sources = []string{r.Source}
			if o.State == "done" {
				o.State = "checking"
			}
		case "requireSource":
			if !keyRE.MatchString(r.Source) {
				return invalid
			}
			o.State = "requested"
			o.Intent.Sources = []string{r.Source}
		default:
			return invalid
		}
		s.Ops[opKey] = o
		s.event(t, p.ID, o.Target, r.Action, r.Source, o.State, 0)
		return nil
	}, Final: func(next *State, t int64, blocks map[string]Barrier) error {
		if r.Action != "reset" && p.check(next, t) != nil {
			return authFailed
		}
		if oldDeadline != 0 && oldDeadline <= t && r.Action != "withdraw" {
			return expired
		}
		if r.Action == "protect" && r.Mode == "deadline" && r.Deadline > 0 && r.Deadline <= t {
			if !r.Terminate || !s.grant(p.ID, r.Target).has("revoke") {
				return review
			}
			next.Dest[r.Target].Status = "expired"
		}
		outcome.Effective = t
		if stop != "" {
			outcome.Accepted = blocks[stop].At
		}
		return nil
	}})
	if err != nil {
		return nil, err
	}
	if r.Action == "reset" {
		return M{"Recovery": recovery}, nil
	}
	v, n, x = e.read()
	if x != nil {
		return nil, x
	}
	if p.check(v.S, n) != nil {
		return nil, authFailed
	}
	if r.Action == "withdraw" && outcome.State == "checking" {
		if err = e.checkWithdrawal(p, r.ID, true); err != nil {
			return nil, locked
		}
		v, n, x = e.read()
		if x != nil {
			return nil, x
		}
		outcome = v.S.Ops[opKey]
	}
	return e.operationView(v, p, outcome, n)
}
func result(s *State, op *Operation, t int64) M {
	out := M{"ID": op.ID, "Action": op.Action, "Target": op.Target, "State": op.State, "Effective": op.Effective, "Effects": op.Effects, "Accepted": op.Accepted, "Checked": op.Checked, "Available": false}
	if d := s.Dest[op.Target]; d != nil && d.active(t) && (op.State == "done" || op.State == "unchanged") {
		ok := true
		for _, src := range op.Intent.Sources {
			if a := d.Pages[src]; a == nil || a.Hold != "" || !a.Approved || op.Published[src] != "" && a.Access != op.Published[src] {
				ok = false
			}
		}
		if ok {
			out["Available"] = true
			out["URL"] = d.URL
			if !d.share() && len(op.Intent.Sources) == 1 {
				out["URL"] = d.pageURL(d.Pages[op.Intent.Sources[0]])
			}
			out["Deadline"] = d.Deadline
		}
	}
	return out
}
