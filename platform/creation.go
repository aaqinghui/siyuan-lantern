package main

import (
	"slices"
	"strings"
)

// The reservation is issued before the user explicitly creates an empty
// document. A directory enumeration never obtains this right after the fact.
func (s *State) birthScope(actor, target, scope string, doc Doc, n int64) string {
	d := s.Dest[target]
	if d == nil || !d.active(n) || d.fixed() || d.Single || d.Pages[doc.Source] != nil || d.Removed[doc.Source] > 0 ||
		s.Barriers[doc.Source] > 0 || d.excluded(doc) || !s.permitted(doc) || !s.currentPath(doc) {
		return ""
	}
	sc := d.Scopes[scope]
	if sc == nil || sc.Mode != "all" || sc.Kind == "doc" || !doc.under(scope) || len(doc.Ancestors) == 0 || doc.Ancestors[len(doc.Ancestors)-1] != scope {
		return ""
	}
	grant := s.grant(actor, target)
	owner := s.grant(sc.Owner, target)
	if !grant.complete() || !grant.has("publish") || !grant.allows(doc) || !grant.manual(doc) || !owner.complete() || !owner.has("publish") || !owner.has("update") {
		return ""
	}
	values := []any{s.Install, s.Recovery, d.ID, d.Recovery, d.Epoch, scope, sc.Epoch, sc.Started, sc.Owner, actor, grant.Epoch, owner.Epoch, doc.Source, doc.Ancestors}
	for _, class := range []string{"path", "private", "restriction"} {
		rule, ok := s.observer(doc, class)
		if !ok || class == "path" && rule.Device != actor {
			return ""
		}
		dev := s.Devices[rule.Device]
		if dev == nil || dev.Status != "active" || dev.Until <= n {
			return ""
		}
		values = append(values, rule.ID, rule.Epoch, dev.Generation)
	}
	for _, key := range doc.Ancestors {
		values = append(values, grant.Manual[key])
	}
	return digest(values)
}
func (e *Engine) birthRequest(s *State, p Principal, r Request, n int64) (Request, error) {
	if p.ID == "author" || p.check(s, n) != nil || !keyRE.MatchString(r.Source) || !keyRE.MatchString(r.Scope) || !keyRE.MatchString(r.Target) || len(r.Sources) > 128 {
		return Request{}, denied
	}
	if s.Facts[key(r.Source, "path")].Order != 0 {
		return Request{}, conflict
	}
	seen := map[string]bool{r.Source: true}
	for _, v := range r.Sources {
		if !keyRE.MatchString(v) || seen[v] {
			return Request{}, invalid
		}
		seen[v] = true
	}
	doc := Doc{Source: r.Source, Ancestors: r.Sources}
	b := s.birthScope(p.ID, r.Target, r.Scope, doc, n)
	if b == "" {
		return Request{}, review
	}
	if !slices.Contains(r.Sources, r.Scope) || strings.TrimSpace(r.Source) == "" {
		return Request{}, review
	}
	return Request{Action: "reserveCreate", Target: r.Target, Source: r.Source, Sources: r.Sources, Scope: r.Scope, Proof: b, Permit: r.Permit}, nil
}
func (e *Engine) reserveCreate(p Principal, r Request) (M, error) {
	v, n, x := e.read()
	if x != nil {
		return nil, x
	}
	req, x := e.birthRequest(v.S, p, r, n)
	if x != nil {
		return nil, x
	}
	if v.grantBlocked(p.ID, r.Target) || v.blocked(v.S.Dest[r.Target], &Page{Doc: Doc{Source: r.Source, Ancestors: r.Sources}}) {
		return nil, conflict
	}
	return M{"Permit": e.permit(v.S, p, req, min(n+120000, p.Until))}, nil
}
func (e *Engine) checkBirth(s *State, p Principal, r Request, n int64) (string, error) {
	if r.Mode != "created" {
		return "", nil
	}
	req, x := e.birthRequest(s, p, r, n)
	if x != nil {
		return "", x
	}
	if r.Kind != "path" || r.Order != 1 || !e.validPermit(s, p, req, n) {
		return "", conflict
	}
	return req.Proof, nil
}
