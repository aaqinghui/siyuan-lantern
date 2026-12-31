package main

import (
	"os"
	"path/filepath"
	"slices"
	"time"
)

func (e *Engine) intact(doc Doc) bool {
	return e.intactWhile(doc, nil)
}

func (e *Engine) intactWhile(doc Doc, allowed func() bool) bool {
	var buf [assetSegment]byte
	for _, h := range hashes(doc) {
		if !e.intactObject(h, buf[:], allowed) {
			return false
		}
	}
	return true
}

func previewProjection(v View, d *Destination) *Destination {
	copy := *d
	copy.Pages = map[string]*Page{}
	for k, p := range d.Pages {
		if !v.blocked(d, p) {
			copy.Pages[k] = p
		}
	}
	return &copy
}

// No public projection exists outside the current destination. Check both
// granted members and pending work before persisting the separate K receipt.
func (e *Engine) verifyWithdrawal(p Principal, opID string) error {
	return e.checkWithdrawal(p, opID, false)
}
func (e *Engine) checkWithdrawal(p Principal, opID string, admitted bool) error {
	return e.write(Change{Actor: p.ID, Op: opID, Action: "verify", finishWithdrawal: admitted, Apply: func(s *State, n int64) error {
		if p.ID != "author" || p.check(s, n) != nil {
			return denied
		}
		o := s.Ops[key(p.ID, opID)]
		if o == nil || o.Action != "withdraw" || len(o.Intent.Sources) != 1 || o.State != "checking" && o.State != "pending_review" {
			return conflict
		}
		src := o.Intent.Sources[0]
		if s.Barriers[src] < 1 {
			return conflict
		}
		for _, d := range s.Dest {
			if o.Result == "syncOnly" && d.fixed() {
				continue
			}
			if d.Pages[src] != nil {
				return conflict
			}
			for _, a := range d.Pages {
				for _, ref := range a.Refs {
					if ref.Source == src && (refOK(d, ref) || ref.Required && a.Hold != "") {
						return conflict
					}
				}
			}
		}
		for _, op := range s.Ops {
			if op.Action == "begin" && op.Created <= o.Effective && (op.State == "review" || op.State == "ready") && slices.Contains(op.Intent.Sources, src) {
				return conflict
			}
		}
		o.Checked = n
		o.State = "done"
		s.event(n, p.ID, "", "verified", src, "done", 0)
		return nil
	}})
}

func (e *Engine) housekeep(v View, n int64) {
	needed := false
	for _, o := range v.S.Ops {
		if (o.State == "review" || o.State == "ready") && n >= o.Until {
			needed = true
			break
		}
	}
	for _, d := range v.S.Dest {
		if d.state(n) == "expired" && d.Status != "expired" {
			needed = true
			break
		}
	}
	if needed {
		_ = e.write(Change{Action: "expire", Apply: func(s *State, t int64) error {
			for _, o := range s.Ops {
				if (o.State == "review" || o.State == "ready") && t >= o.Until {
					o.State = "expired"
					o.Confirm = ""
					o.Docs = nil
					o.Intent.Password = ""
				}
			}
			for _, d := range s.Dest {
				if d.state(t) == "expired" && d.Status != "expired" {
					d.Status = "expired"
					d.Session++
					d.Epoch++
					d.Revision++
					d.pause()
					s.event(t, "system", d.ID, "expired", "", "expired", 0)
				}
			}
			return nil
		}})
	}
	// Keep an hour's grace for interrupted uploads. Confirm reachability again
	// under the writer lock and never delete a referenced object or a backup.
	if !e.writer.TryLock() {
		return
	}
	defer e.writer.Unlock()
	if !e.files.TryLock() {
		return
	}
	defer e.files.Unlock()
	v, n, x := e.read()
	if x != nil {
		return
	}
	keep := reachable(v.S, n, "")
	for _, dir := range []string{"objects", "staging"} {
		path := filepath.Join(e.Data, dir)
		entries, _ := os.ReadDir(path)
		for _, item := range entries {
			if !hashRE.MatchString(item.Name()) || keep[item.Name()] {
				continue
			}
			info, err := item.Info()
			if err != nil || info.ModTime().After(time.UnixMilli(n).Add(-time.Hour)) {
				continue
			}
			file := filepath.Join(path, item.Name())
			if dir == "staging" {
				_ = os.RemoveAll(file)
			} else {
				if os.Remove(file) == nil {
					e.corpus.Delete(item.Name())
					e.projection.entries.Delete(item.Name())
				}
			}
		}
	}
}
