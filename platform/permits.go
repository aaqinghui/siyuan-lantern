package main

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"slices"
	"strconv"
	"strings"
)

// Permits are short-lived and not saved in the database. A delayed initial
// request cannot acquire a new authority epoch merely by reaching the server.
func (e *Engine) permit(s *State, p Principal, r Request, until int64) string {
	r.Permit = ""
	r.Authorize = false
	r.Reauth = ""
	parts := []any{s.Install, p, until, r}
	if r.Action == "begin" {
		o := &Operation{Actor: p.ID, ID: r.ID, Intent: r.Intent}
		parts = append(parts, baseline(s, o))
		for _, src := range r.Intent.Sources {
			for _, kind := range []string{"path", "restriction", "private"} {
				parts = append(parts, s.Facts[key(src, kind)].Version)
			}
		}
	} else {
		parts = append(parts, s.grant(p.ID, r.Target).Epoch)
		if d := s.Dest[r.Target]; d != nil {
			parts = append(parts, d.Recovery)
		}
	}
	mac := hmac.New(sha256.New, e.permitKey)
	mac.Write(encode(parts))
	return strconv.FormatInt(until, 10) + "." + hex.EncodeToString(mac.Sum(nil))
}
func (e *Engine) validPermit(s *State, p Principal, r Request, t int64) bool {
	prefix, _, _ := strings.Cut(r.Permit, ".")
	until, x := strconv.ParseInt(prefix, 10, 64)
	return x == nil && until > t && same(r.Permit, e.permit(s, p, r, until))
}
func (e *Engine) authorize(s *State, p Principal, r Request, t int64) (any, error) {
	if !keyRE.MatchString(r.ID) || len(r.Docs) > 0 || s.Ops[key(p.ID, r.ID)] != nil {
		return nil, conflict
	}
	if r.Action == "begin" {
		if len(r.Intent.Sources)+len(r.Intent.Remove) > 2000 {
			return nil, invalid
		}
		if x := s.canPublish(&Operation{Actor: p.ID, Intent: r.Intent}, t); x != nil {
			return nil, x
		}
	} else if !slices.Contains([]string{"group", "withdraw", "backup", "drill", "restore"}, r.Action) {
		if x := s.canChange(p, r, t); x != nil {
			return nil, x
		}
	} else if p.ID != "author" && r.Action != "group" {
		return nil, denied
	}
	return M{"Permit": e.permit(s, p, r, min(t+120000, p.Until))}, nil
}
