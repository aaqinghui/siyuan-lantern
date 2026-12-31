package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
)

func (e *Engine) domain(p Principal, r Request, n int64) (M, error) {
	u, x := canonical(r.URL)
	if x != nil {
		return nil, x
	}
	if !strings.HasPrefix(u, "https://") {
		return nil, invalid
	}
	challenge := id()
	e.auth.Lock()
	defer e.auth.Unlock()
	e.auth.proofs["dns/"+challenge] = fmt.Sprintf("%d|%s|%d", p.Generation, u, n+600000)
	return M{"Address": rootOf(u) + "proof/" + challenge, "Challenge": challenge}, nil
}
func (e *Engine) verified(p Principal, u, k string, n int64) bool {
	e.auth.Lock()
	defer e.auth.Unlock()
	data := strings.Split(e.auth.proofs["ok/"+k], "|")
	if len(data) != 3 {
		return false
	}
	until, _ := strconv.ParseInt(data[2], 10, 64)
	return n < until && data[0] == fmt.Sprint(p.Generation) && data[1] == u
}
func (e *Engine) proof(w http.ResponseWriter, r *http.Request, root string, n int64) {
	k := strings.TrimPrefix(r.URL.Path, "/proof/")
	e.auth.Lock()
	defer e.auth.Unlock()
	value := e.auth.proofs["dns/"+k]
	data := strings.Split(value, "|")
	if len(data) != 3 || rootOf(data[1]) != root || r.Method != "GET" {
		neutral(w, 404)
		return
	}
	until, _ := strconv.ParseInt(data[2], 10, 64)
	if until <= n {
		neutral(w, 404)
		return
	}
	e.auth.proofs["ok/"+k] = value
	delete(e.auth.proofs, "dns/"+k)
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	io.WriteString(w, "入口已到达。请回到后台核对域名和路径。")
}

// The contract is a compatibility boundary, never a substitute for device
// authorization. Older clients may still inspect or cancel an existing task.
const publicationContract = "1.4-content1-rules3-birth-cells-checks-preview-edits-delete-witness-diff-guardrefs-selection"

func contract() M {
	return M{
		"SingleShare": true, "Major": 1, "Minor": 4, "Content": 1, "Rules": 3,
		"Capabilities": []string{"birth", "cells", "checks", "preview", "edits", "delete-witness", "diff", "guardrefs", "selection"},
	}
}
func compatible(r *http.Request) bool {
	return len(r.Header.Values("X-Lantern-Contract")) == 1 && r.Header.Get("X-Lantern-Contract") == publicationContract
}

var incompatible = &fault{412, "incompatible", "设备与平台的内容格式或识别规则不同，请安装配套版本。可从 Web 后台核对现状并撤回。"}

func (e *Engine) snapshot(p Principal, v View, n int64) M {
	s := v.S
	admin := p.ID == "author"
	out := M{"Now": n, "Days": s.Settings.Days, "PasswordDefault": s.Settings.PasswordDefault, "Name": s.Settings.Name, "Zone": s.Settings.Zone, "Protocol": 1, "Contract": contract()}
	dest := []M{}
	for _, d := range s.Dest {
		g := s.grant(p.ID, d.ID)
		if !g.has("view") || v.blocked(d, nil) || v.grantBlocked(p.ID, d.ID) {
			continue
		}
		full := len(g.Members) == 0 && len(g.Roots) == 0 && len(g.Blocked) == 0
		a := M{"ID": d.ID, "Name": d.Name, "Kind": d.Kind, "Status": d.state(n), "Grant": g, "Follow": d.Follow, "Single": d.Single}
		if full {
			if !d.share() || d.active(n) {
				a["URL"] = d.URL
			}
			a["Deadline"] = d.Deadline
			a["Protected"] = d.Password != ""
			a["Revision"] = d.Revision
			if g.full() {
				scopes := map[string]Scope{}
				for k, sc := range d.Scopes {
					c := *sc
					if !admin && c.Owner != "" && c.Owner != p.ID {
						c.Owner = "other"
					}
					scopes[k] = c
				}
				a["Scopes"] = scopes
				if !admin {
					births := map[string][]string{}
					for _, sc := range d.Scopes {
						if sc.Mode == "all" && sc.Owner == p.ID {
							for k, f := range s.Facts {
								if f.Kind != "created" || f.Birth == "" || !strings.HasSuffix(k, "/path") {
									continue
								}
								src := strings.TrimSuffix(k, "/path")
								if f.Birth == s.birthScope(f.Device, d.ID, sc.Root, Doc{Source: src, Ancestors: f.Path}, n) {
									births[sc.Root] = append(births[sc.Root], src)
								}
							}
						}
					}
					a["NewMembers"] = births
				}
				a["Exclude"] = d.Exclude
			}
		}
		if admin {
			a["Intro"] = d.Intro
			a["Note"] = d.Note
			a["Home"] = d.Home
			a["Icon"] = d.Icon
			a["Color"] = d.Color
			a["CleanAt"] = d.CleanAt
			a["Deleted"] = d.Deleted
			a["Policy"] = d.Policy
			a["Redirects"] = d.Redirects
			a["NeedsPassword"] = d.NeedsPassword
		}
		pages := []M{}
		for _, page := range d.Pages {
			if !g.allows(page.Doc) || v.blocked(d, page) {
				continue
			}
			m := M{"Source": page.Source, "Title": page.title(), "Version": page.Version, "Updated": page.Updated, "Approved": page.Approved}
			if full {
				m["Hold"] = page.Hold
				m["Order"] = page.Order
				m["Alias"] = page.Alias
				m["Root"] = page.Primary
				m["Signature"] = page.Signature
				m["Stamp"] = page.Stamp
				if g.complete() {
					var originals []M
					for _, a := range page.Assets {
						originals = append(originals, M{"Name": a.Name, "Hash": a.InputHash})
					}
					m["ApprovedFiles"] = originals
					m["SourceTitleMark"] = page.SourceTitleMark
					m["BodyMark"] = page.SourceBodyMark
					if page.SourceBodyMark == "" {
						m["BodyMark"] = page.Body
						m["LegacySource"] = true
					}
					if len(page.Selections) > 0 && page.Hold == "" && (admin || d.active(n) || d.Status == "draft") {
						m["Selections"] = page.Selections
					}
					if len(page.Selections) > 0 && page.Hold != "" || len(page.TableEvidence) > 0 && len(page.Selections) == 0 {
						m["DynamicUnknown"] = true
					}
					m["TitleFixed"] = page.TitleFixed || page.Override != ""
					m["RequiredRefs"] = requiredRefs(page)
					m["SourceOrderMark"] = page.SourceOrderMark
					m["ReferenceReview"] = slices.ContainsFunc(page.Refs, func(r Reference) bool { return r.Access != "" && !refOK(d, r) })
				}
				m["Parent"] = page.Parent
				m["Ancestors"] = page.Ancestors
				if d.active(n) && page.Approved && page.Hold == "" {
					m["URL"] = d.pageURL(page)
				}
			}
			if admin {
				m["First"] = page.First
				m["Policy"] = page.Policy
				m["Override"] = page.Override
				m["Pinned"] = page.Pinned
				m["ManualOrder"] = page.ManualOrder
				m["Assets"] = page.Assets
				m["Refs"] = page.Refs
				m["Roots"] = page.Roots
				m["Parent"] = page.Parent
			}
			pages = append(pages, m)
		}
		sort.Slice(pages, func(i, j int) bool {
			if full && pages[i]["Order"] != pages[j]["Order"] {
				return pages[i]["Order"].(int) < pages[j]["Order"].(int)
			}
			return pages[i]["Source"].(string) < pages[j]["Source"].(string)
		})
		a["Pages"] = pages
		dest = append(dest, a)
	}
	sort.Slice(dest, func(i, j int) bool { return dest[i]["ID"].(string) < dest[j]["ID"].(string) })
	out["Dest"] = dest
	operations := []M{}
	for _, o := range s.Ops {
		if !admin && o.State == "requested" {
			allowed := false
			for _, d := range s.Dest {
				if s.grant(p.ID, d.ID).complete() && len(o.Intent.Sources) == 1 && d.Pages[o.Intent.Sources[0]] != nil {
					allowed = true
					break
				}
			}
			if !allowed {
				continue
			}
		} else if !admin && (o.Action != "begin" || !canSeeOperation(s, p.ID, o)) {
			continue
		}
		if o.State == "review" || o.State == "ready" || o.State == "requested" || admin && (o.State == "pending_review" || o.State == "checking") {
			state := o.State
			if o.Action == "begin" && (o.Until <= n || !validBase(s, o)) {
				state = "conflict"
			}
			operations = append(operations, M{"ID": o.ID, "Actor": o.Actor, "Target": o.Target, "Created": o.Created, "Until": o.Until, "State": state, "Sources": o.Intent.Sources, "Auto": o.Intent.Auto})
		}
	}
	out["Operations"] = operations
	if admin {
		devices := []M{}
		e.auth.Lock()
		for _, d := range s.Devices {
			devices = append(devices, M{"ID": d.ID, "Name": d.Name, "Requested": d.Requested, "RequestedAt": d.RequestedAt, "Status": d.Status, "Created": d.Created, "Until": d.Until, "Online": e.auth.online[d.ID], "LastCheck": e.latestReport(s, d), "Grants": d.Grants, "Origin": d.Origin})
		}
		e.auth.Unlock()
		sort.Slice(devices, func(i, j int) bool { return devices[i]["Created"].(int64) > devices[j]["Created"].(int64) })
		out["Devices"] = devices
		out["Settings"] = s.Settings
		out["Events"] = s.Events
		out["Observers"] = s.Observers
		out["Version"] = s.Seq
		out["Maintenance"] = e.report()
	} else {
		out["New"] = s.grant(p.ID, "new")
		out["DeviceUntil"] = p.Until
		out["Requested"] = s.Devices[p.ID].Requested
		// Only expose the same live results that this creator may still query.
		created := map[string]M{}
		for _, op := range s.Ops {
			if op.Action != "begin" || op.Intent.Target != "new" || !op.Intent.Single || len(op.Intent.Sources) != 1 || !canSeeOperation(s, p.ID, op) || op.State != "done" {
				continue
			}
			src := op.Intent.Sources[0]
			if prior := created[src]; prior != nil && prior["Effective"].(int64) >= op.Effective {
				continue
			}
			if r, x := e.operationView(v, p, op, n); x == nil && r["Available"] == true {
				created[src] = M{"URL": r["URL"], "Target": op.Target, "Effective": op.Effective, "Deadline": r["Deadline"]}
			}
		}
		out["CreatedShares"] = created
		var rules []Observer
		orders := map[string]int64{}
		for _, rule := range s.Observers {
			if rule.Device == p.ID {
				rules = append(rules, rule)
				for k, f := range s.Facts {
					if f.Rule == rule.ID {
						orders[k] = f.Order
					}
				}
			}
		}
		out["Observers"] = rules
		facts := map[string]Fact{}
		for k := range orders {
			facts[k] = s.Facts[k]
		}
		out["Facts"] = facts
		out["Orders"] = orders
	}
	return out
}
func available(path string) uint64 {
	var st syscall.Statfs_t
	if syscall.Statfs(path, &st) != nil {
		return 0
	}
	return uint64(st.Bavail) * uint64(st.Bsize)
}
func decode(r *http.Request, x any) error {
	d := json.NewDecoder(r.Body)
	d.DisallowUnknownFields()
	if d.Decode(x) != nil || d.Decode(&struct{}{}) != io.EOF {
		return invalid
	}
	return nil
}

type guarded struct {
	view  View
	until int64
	data  any
}

func (e *Engine) api(w http.ResponseWriter, r *http.Request, v View, t int64, path string) (any, error) {
	if path == "identity" || path == "device/pair" {
		var l Login
		if decode(r, &l) != nil {
			return nil, invalid
		}
		if path == "device/pair" && l.Action == "capabilities" {
			return contract(), nil
		}
		if path == "device/pair" && l.Action == "pair" && !compatible(r) {
			return nil, incompatible
		}
		if (l.Action == "pair" || l.Action == "check") != (path == "device/pair") {
			return nil, denied
		}
		return e.identity(w, r, l)
	}
	admin := strings.HasPrefix(path, "admin/")
	if !admin && !strings.HasPrefix(path, "device/") {
		return nil, denied
	}
	p, x := e.principal(r, v, t, admin)
	if x != nil {
		return nil, x
	}
	if path == "device/upload" {
		if !compatible(r) {
			return nil, incompatible
		}
		return e.upload(p, r)
	}
	if path != "admin/action" && path != "device/action" {
		return nil, denied
	}
	var a Request
	if decode(r, &a) != nil {
		return nil, invalid
	}
	if !admin && !compatible(r) && (a.Authorize || !slices.Contains([]string{"snapshot", "query", "cancel"}, a.Action)) {
		return nil, incompatible
	}
	if e.NoBackup && slices.Contains([]string{"backup", "restore", "drill", "maintenanceStatus"}, a.Action) {
		return nil, denied
	}
	if admin && strings.HasPrefix(a.ID, "mjob-") && a.Action != "maintenanceStatus" && !(a.Mode == "background" && (a.Action == "backup" || a.Action == "drill" || a.Action == "restore")) {
		return nil, invalid
	}
	if a.Authorize {
		return e.authorize(v.S, p, a, t)
	}
	if a.Action == "begin" || a.Action == "group" || !admin && slices.Contains([]string{"protect", "remove", "sync", "revoke"}, a.Action) {
		if v.S.Ops[key(p.ID, a.ID)] == nil && !e.validPermit(v.S, p, a, t) {
			return nil, conflict
		}
	}
	switch a.Action {
	case "requestShare":
		if admin || !documentID.MatchString(a.Source) {
			return nil, denied
		}
		// An authenticated device can request one document only. A request
		// never changes any right. Compare the old ID to refuse stale retries.
		if !e.auth.limit(r, "requestShare", 30) {
			return nil, limited
		}
		err := e.write(Change{Action: a.Action, Actor: p.ID, Apply: func(next *State, now int64) error {
			if err := p.check(next, now); err != nil {
				return err
			}
			d := next.Devices[p.ID]
			if d.Requested != a.Root && d.Requested != a.Source {
				return conflict
			}
			d.Requested = a.Source
			d.RequestedAt = now
			return nil
		}})
		return M{"OK": err == nil}, err
	case "maintenanceStatus":
		if !admin {
			return nil, denied
		}
		out, err := e.maintenanceStatus(p, a.ID)
		if err != nil {
			return nil, err
		}
		return guarded{v, p.Until, out}, nil
	case "snapshot":
		return guarded{v, p.Until, e.snapshot(p, v, t)}, nil
	case "preview":
		d := v.S.Dest[a.Target]
		g := v.S.grant(p.ID, a.Target)
		if v.grantBlocked(p.ID, a.Target) {
			return nil, denied
		}
		if d == nil || !g.has("view") || v.blocked(d, nil) {
			return nil, denied
		}
		if !g.complete() {
			return nil, review
		}
		d = previewProjection(v, d)
		page := d.Pages[a.Source]
		if page == nil || v.blocked(d, page) || page.Hold != "" || !e.intact(page.Doc) {
			return nil, denied
		}
		if !admin && !d.active(t) && d.Status != "draft" {
			return nil, denied
		}
		return guarded{v, minDeadline(p.Until, d.Deadline), M{"Title": page.title(), "Preview": e.preview(d, page), "Files": assetNames(page)}}, nil
	case "verify":
		if !admin {
			return nil, denied
		}
		if err := e.verifyWithdrawal(p, a.ID); err != nil {
			return nil, err
		}
		a.Action = "query"
		return e.publishing(p, a)
	case "begin", "stage", "commit", "query", "cancel", "group":
		return e.publishing(p, a)
	case "reportCheck":
		return e.reportCheck(p, v, t, a.Issues)
	case "reserveCreate":
		return e.reserveCreate(p, a)
	case "challenge", "observe":
		return e.observe(p, a)
	case "logout":
		if !admin {
			return nil, denied
		}
		if err := e.forget(r, v.S); err != nil {
			return nil, err
		}
		http.SetCookie(w, authorCookie("", v.S, -1))
		return M{"OK": true}, nil
	}
	if admin {
		switch a.Action {
		case "domain":
			return e.domain(p, a, t)
		case "manualScope", "grant", "device", "observeRule", "reset", "restore", "drill", "purge", "backup", "withdraw":
			if !e.auth.limit(r, "reauth", 30) {
				return nil, limited
			}
			if _, x = e.auth.password(a.Reauth, v.S.Auth.Login, true); x != nil {
				return nil, authFailed
			}
		}
		if a.Action == "backup" || a.Action == "restore" || a.Action == "drill" {
			if a.Mode == "background" {
				return e.submitMaintenance(p, a)
			}
			return e.maintain(p, a)
		}
	}
	out, err := e.command(p, a)
	if err != nil {
		return nil, err
	}
	if a.Action == "reset" {
		return out, nil
	}
	current, at, x := e.read()
	if x != nil || p.check(current.S, at) != nil {
		return nil, locked
	}
	if op := current.S.Ops[key(p.ID, a.ID)]; op != nil {
		out, x = e.operationView(current, p, op, at)
		if x != nil {
			return nil, x
		}
	}
	return guarded{current, p.Until, out}, nil
}
func errorJSON(w http.ResponseWriter, x error) {
	f := locked
	errors.As(x, &f)
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(f.Code)
	w.Write(encode(M{"Error": f.Reason, "Message": f.Message, "Request": id()[:12]}))
}
func (e *Engine) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("Cache-Control", "private, no-store, max-age=0")
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("X-Robots-Tag", "noindex, nofollow")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Content-Security-Policy", "default-src 'none'; img-src 'self' data:; style-src 'self'; script-src 'self'; media-src 'self'; connect-src 'self'; frame-src 'self' blob:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
	v, t, err := e.read()
	if err != nil {
		neutral(w, 503)
		return
	}
	scheme := "http"
	if r.TLS != nil {
		scheme = "https"
		if !strings.EqualFold(strings.Split(r.Host, ":")[0], r.TLS.ServerName) {
			neutral(w, 404)
			return
		}
	}
	if e.Proxy != "" {
		ip, _, _ := net.SplitHostPort(r.RemoteAddr)
		if ip != e.Proxy || r.Header.Get("X-Forwarded-Proto") != "https" || len(r.Header.Values("X-Forwarded-Proto")) != 1 {
			neutral(w, 404)
			return
		}
		scheme = "https"
	}
	base := v.S.Settings.Base
	root, x := canonical(scheme + "://" + r.Host + "/")
	path := r.URL.Path
	if e.maintenanceClosed() && (root != base || (r.Method != "GET" && r.Method != "HEAD") || !slices.Contains([]string{"/readyz", "/healthz", "/admin/", "/admin/NOTICE-ui.txt", "/static/reader.css"}, path)) {
		neutral(w, 503)
		return
	}
	if x != nil || strings.ContainsAny(path, "%\\") || strings.Contains(path, "//") || strings.Contains(path, "/..") || strings.Contains(path, "/.") || r.URL.RawPath != "" || len(r.URL.RawQuery) > 4096 {
		neutral(w, 404)
		return
	}
	if strings.HasPrefix(path, "/proof/") {
		e.proof(w, r, root, t)
		return
	}
	trusted := root == base
	if !trusted {
		for _, d := range v.S.Dest {
			if !d.share() && rootOf(d.URL) == root {
				trusted = true
			}
			for _, u := range d.Redirects {
				if rootOf(u) == root {
					trusted = true
				}
			}
		}
	}
	if !trusted {
		neutral(w, 404)
		return
	}
	if path == "/readyz" && root == base {
		e.maintenance.Lock()
		ok := !e.maintenance.Checking && e.maintenance.Error == "" && v.S.Auth.Login != ""
		e.maintenance.Unlock()
		if !ok || !e.readyForSwitch(v) {
			neutral(w, 503)
			return
		}
		if e.NoBackup {
			admission := "open"
			if e.maintenanceClosed() {
				admission = "closed"
			}
			w.Header().Set("X-Lantern-Admission", admission)
		}
		w.Header().Set("X-Lantern-Contract", publicationContract)
		w.Header().Set("X-Lantern-Backup-Mode", e.mode())
		io.WriteString(w, "ready")
		return
	}
	if path == "/healthz" {
		io.WriteString(w, "ready")
		return
	}
	if strings.HasPrefix(path, "/api/v1/") && root == base {
		endpoint := strings.TrimPrefix(path, "/api/v1/")
		origin := r.Header.Get("Origin")
		if strings.HasPrefix(endpoint, "device/") {
			if origin != "" {
				u, x := url.Parse(origin)
				if x != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Hostname() != "127.0.0.1" && u.Hostname() != "localhost" || u.Path != "" || u.User != nil {
					errorJSON(w, denied)
					return
				}
				h.Set("Access-Control-Allow-Origin", origin)
				h.Set("Vary", "Origin")
				h.Set("Access-Control-Allow-Headers", "Content-Type, X-Device, X-Proof, X-Lantern, X-Lantern-Contract")
				h.Set("Access-Control-Allow-Methods", "POST")
			}
			if r.Method == "OPTIONS" {
				w.WriteHeader(204)
				return
			}
		} else if origin != strings.TrimSuffix(base, "/") {
			errorJSON(w, denied)
			return
		}
		if r.Method != "POST" || r.Header.Get("X-Lantern") != "1" {
			errorJSON(w, invalid)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 32<<20)
		obj, x := e.api(w, r, v, t, endpoint)
		if x != nil {
			errorJSON(w, x)
			return
		}
		b := encode(obj)
		if wrapped, ok := obj.(guarded); ok {
			b = encode(wrapped.data)
			if obj, ok := wrapped.data.(M); ok {
				if limit, ok := obj["Deadline"].(int64); ok && limit > 0 && obj["Available"] == true {
					wrapped.until = minDeadline(wrapped.until, limit)
				}
			}
			obj = wrapped
			if !e.allow(wrapped.view, wrapped.until) {
				errorJSON(w, conflict)
				return
			}
		}
		h.Set("Content-Type", "application/json; charset=utf-8")
		if wrapped, ok := obj.(guarded); ok {
			e.send(w, r, wrapped.view, wrapped.until, http.StatusOK, b)
			return
		}
		w.Write(b)
		return
	}
	if path == "/static/reader.css" || path == "/static/reader.js" {
		static(w, path[8:], "reader")
		return
	}
	if root == base && path == "/admin/NOTICE-ui.txt" {
		static(w, "NOTICE-ui.txt", "dist/admin")
		return
	}
	if root == base && (path == "/admin" || path == "/admin/") {
		static(w, "index.html", "dist/admin")
		return
	}
	if root == base && strings.HasPrefix(path, "/admin/assets/") {
		file := strings.TrimPrefix(path, "/admin/")
		if strings.Count(file, "/") == 1 {
			static(w, file, "dist/admin")
			return
		}
	}
	e.visitor(w, r, v, t, root)
}
func static(w http.ResponseWriter, name, dir string) {
	b, x := os.ReadFile(filepath.Join(dir, name))
	if x != nil {
		neutral(w, 404)
		return
	}
	w.Header().Set("Content-Type", mimeType(name))
	io.Copy(w, bytes.NewReader(b))
}
func mimeType(name string) string {
	if strings.HasSuffix(name, ".txt") {
		return "text/plain; charset=utf-8"
	}
	if strings.HasSuffix(name, ".css") {
		return "text/css"
	}
	if strings.HasSuffix(name, ".js") {
		return "application/javascript"
	}
	return "text/html; charset=utf-8"
}
