package main

import "slices"

// A check report conveys diagnostic state, never authority. Only an existing,
// visible member may be reported. An empty report does not remove any copy.
type CheckIssue struct{ Target, Source, Reason string }
type CheckSummary struct {
	At, Generation, Recovery int64
	Issues                   []CheckIssue
}

func (e *Engine) reportCheck(p Principal, v View, n int64, issues []CheckIssue) (M, error) {
	if p.ID == "author" || p.check(v.S, n) != nil || len(issues) > 1000 {
		return nil, denied
	}
	safe := make([]CheckIssue, 0, len(issues))
	for _, i := range issues {
		d := v.S.Dest[i.Target]
		if d == nil || !v.S.grant(p.ID, i.Target).complete() || v.grantBlocked(p.ID, i.Target) || d.Pages[i.Source] == nil || !slices.Contains([]string{"missing", "restricted", "changed", "unstable", "conflict", "asset", "complex", "empty"}, i.Reason) {
			continue
		}
		safe = append(safe, i)
	}
	e.auth.Lock()
	e.auth.reports[p.ID] = CheckSummary{n, p.Generation, p.Recovery, safe}
	e.auth.Unlock()
	return M{"Received": true}, nil
}
func (e *Engine) latestReport(s *State, d *Device) *CheckSummary {
	last := e.auth.reports[d.ID]
	if last.At == 0 || last.Generation != d.Generation || last.Recovery != s.Recovery || d.Status != "active" {
		return nil
	}
	out := last
	out.Issues = nil
	for _, i := range last.Issues {
		dst := s.Dest[i.Target]
		if dst != nil && dst.Pages[i.Source] != nil && s.grant(d.ID, i.Target).complete() {
			out.Issues = append(out.Issues, i)
		}
	}
	return &out
}
