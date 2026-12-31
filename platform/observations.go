package main

import (
	"slices"
	"strings"
)

func (s *State) observer(doc Doc, class string) (Observer, bool) {
	var found Observer
	for _, rule := range s.Observers {
		if rule.Device == "" || rule.Class != class || !doc.under(rule.Root) {
			continue
		}
		excluded := false
		for _, k := range rule.Exclude {
			if doc.under(k) {
				excluded = true
			}
		}
		if excluded {
			continue
		}
		if found.ID != "" {
			return Observer{}, false
		}
		found = rule
	}
	return found, found.Device != ""
}
func (s *State) permitted(doc Doc) bool {
	for _, src := range append(slices.Clone(doc.Ancestors), doc.Source) {
		for _, class := range []string{"path", "restriction", "private"} {
			f := s.Facts[key(src, class)]
			if f.Kind == "draft" || f.Kind == "exclude" || f.Kind == "deleted" || f.Kind == "private" && src == doc.Source {
				return false
			}
		}
	}
	return true
}

// A report about a move invalidates material collected under the old chain.
func (s *State) currentPath(doc Doc) bool {
	for j, src := range append(slices.Clone(doc.Ancestors), doc.Source) {
		f := s.Facts[key(src, "path")]
		if f.Kind == "left" || (f.Kind == "moved" || f.Kind == "created") && !slices.Equal(f.Path, doc.Ancestors[:j]) {
			return false
		}
	}
	return true
}
func (s *State) factStamp(doc Doc) string {
	var stamps []any
	for _, src := range append(slices.Clone(doc.Ancestors), doc.Source) {
		for _, class := range []string{"path", "restriction", "private"} {
			f := s.Facts[key(src, class)]
			stamps = append(stamps, f.Version)
		}
	}
	for _, class := range []string{"path", "restriction", "private"} {
		rule, ok := s.observer(doc, class)
		stamps = append(stamps, ok, rule.ID, rule.Epoch)
	}
	return digest(stamps)
}
func (s *State) authorizeFact(p Principal, r Request, n int64) (Observer, error) {
	if p.check(s, n) != nil || !keyRE.MatchString(r.Source) || len(r.Sources) > 128 || !hashRE.MatchString(r.Proof) {
		return Observer{}, denied
	}
	for _, a := range r.Sources {
		if !keyRE.MatchString(a) || a == r.Source {
			return Observer{}, invalid
		}
	}
	rule, ok := s.observer(Doc{Source: r.Source, Ancestors: r.Sources}, r.Kind)
	if !ok || rule.Device != p.ID || rule.Epoch != r.Epoch || rule.ID != r.Root {
		return Observer{}, review
	}
	f := s.Facts[key(r.Source, r.Kind)]
	if f.Rule != "" && f.Rule != rule.ID {
		old := s.Observers[f.Rule]
		if old.Device != "" && old.Epoch == f.Epoch {
			return Observer{}, conflict
		}
	}
	if r.Mode == "left" && (f.Device != p.ID || f.Rule != rule.ID || f.Epoch != rule.Epoch || f.Kind == "left" || !slices.Equal(r.Sources, f.Path) || !slices.Contains(f.Path, rule.Root)) {
		return Observer{}, conflict
	}
	if r.Mode == "deleted" && (r.Scope != "history-delete-v1" || !slices.Contains([]string{"clear", "created", "moved"}, f.Kind) || f.Proof == r.Proof || f.Device != p.ID || f.Rule != rule.ID || f.Epoch != rule.Epoch || f.Order == 0 || !slices.Equal(r.Sources, f.Path)) {
		return Observer{}, conflict
	}
	if r.Order != f.Order+1 {
		return Observer{}, conflict
	}
	if !slices.Contains(strings.Fields(map[string]string{"restriction": "draft exclude clear", "private": "private clear", "path": "moved created deleted left clear"}[r.Kind]), r.Mode) {
		return Observer{}, invalid
	}
	return rule, nil
}
func (e *Engine) observe(p Principal, r Request) (any, error) {
	if p.ID == "author" {
		return nil, denied
	}
	v, t, x := e.read()
	if x != nil {
		return nil, x
	}
	rule, x := v.S.authorizeFact(p, r, t)
	if x != nil {
		return nil, x
	}
	if _, x = e.checkBirth(v.S, p, r, t); x != nil {
		return nil, x
	}
	base := digest([]any{p, r.Source, r.Kind, r.Order, r.Epoch, r.Mode, r.Proof, r.Sources, r.Target, r.Scope, r.Permit, r.Root})
	if r.Action == "challenge" {
		code := id()
		e.auth.Lock()
		e.auth.proofs[code] = base
		e.auth.Unlock()
		return M{"Challenge": code}, nil
	}
	e.auth.Lock()
	ok := same(e.auth.proofs[r.Challenge], base)
	delete(e.auth.proofs, r.Challenge)
	e.auth.Unlock()
	if !ok {
		return nil, conflict
	}
	stop := ""
	if r.Mode != "clear" && r.Mode != "created" {
		stop, x = e.stop(Barrier{Kind: "fact", Source: r.Source, Actor: p.ID, Operation: r.ID}, func(s *State, t int64) error { _, x := s.authorizeFact(p, r, t); return x })
		if x != nil {
			return nil, x
		}
	}
	err := e.write(Change{Action: "observe", Actor: p.ID, Op: r.ID, Stop: stop, Apply: func(s *State, t int64) error {
		if _, x := s.authorizeFact(p, r, t); x != nil {
			return x
		}
		k := key(r.Source, r.Kind)
		old := s.Facts[k]
		version := old.Version
		if old.Kind != r.Mode || old.Proof != r.Proof || !slices.Equal(old.Path, r.Sources) || old.Epoch != rule.Epoch {
			version++
		}
		birth, err := e.checkBirth(s, p, r, t)
		if err != nil {
			return err
		}
		s.Facts[k] = Fact{Device: p.ID, Rule: rule.ID, Kind: r.Mode, Proof: r.Proof, Order: r.Order, Epoch: rule.Epoch, Version: version, Path: r.Sources, Birth: birth}
		for _, d := range s.Dest {
			if d.fixed() {
				continue
			}
			for src, a := range d.Pages {
				if !a.under(r.Source) {
					continue
				}
				switch r.Mode {
				case "private":
					if src == r.Source {
						a.Hold = "私密标记待复核"
						d.Revision++
						cascade(d)
					}
				case "draft", "exclude", "deleted":
					removePage(d, src, t)
				case "left":
					// The prior observer can attest only that an ID left its old
					// subtree. The new parent chain is never supplied by this observer.
					scopeIndex := slices.Index(old.Path, rule.Root)
					lost := old.Path[scopeIndex:]
					a.Roots = slices.DeleteFunc(a.Roots, func(root string) bool { return slices.Contains(lost, root) })
					if len(a.Roots) == 0 {
						removePage(d, src, t)
						continue
					}
					if !slices.Contains(a.Roots, a.Primary) {
						a.Primary = a.Roots[0]
					}
					if slices.Contains(lost, a.Parent) {
						a.Parent = ""
					}
					d.Revision++
				case "moved":
					path := slices.Clone(r.Sources)
					if src != r.Source {
						idx := slices.Index(a.Ancestors, r.Source)
						path = append(path, a.Ancestors[idx:]...)
					}
					a.Ancestors = path
					if !slices.Contains(path, a.Parent) {
						a.Parent = ""
						for j := len(path) - 1; j >= 0; j-- {
							if d.Pages[path[j]] != nil {
								a.Parent = path[j]
								break
							}
						}
					}
					a.Roots = slices.DeleteFunc(a.Roots, func(root string) bool { return !a.under(root) })
					if len(a.Roots) > 0 && !slices.Contains(a.Roots, a.Primary) {
						a.Primary = a.Roots[0]
					}
					if len(a.Roots) == 0 || d.excluded(a.Doc) || !s.permitted(a.Doc) {
						removePage(d, src, t)
					} else {
						d.Revision++
					}
				}
			}
		}
		s.event(t, p.ID, "", "observe", r.Source, r.Mode, version)
		return nil
	}})
	return M{"State": "verified", "Order": r.Order}, err
}
