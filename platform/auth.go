package main

import (
	"crypto/subtle"
	"encoding/hex"
	"golang.org/x/crypto/argon2"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type Session struct {
	Actor                       string
	Generation, Until, Recovery int64
}
type bucket struct {
	n     int
	until int64
}
type Sessions struct {
	small   bool
	trimAt  atomic.Int64
	reports map[string]CheckSummary
	sync.Mutex
	tokens           map[string]Session
	rates            map[string]bucket
	readers, authors chan struct{}
	waiting          chan struct{}
	priority         sync.Mutex
	quiet            chan struct{}
	online           map[string]int64
	proofs           map[string]string
}

func newSessions() *Sessions {
	return &Sessions{reports: map[string]CheckSummary{}, tokens: map[string]Session{}, rates: map[string]bucket{}, readers: make(chan struct{}, min(3, max(1, runtime.GOMAXPROCS(0)/2))), waiting: make(chan struct{}, 8), authors: make(chan struct{}, 2), online: map[string]int64{}, proofs: map[string]string{}}
}
func (a *Sessions) limit(r *http.Request, action string, n int) bool {
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	a.Lock()
	defer a.Unlock()
	now := nowMS()
	k := ip + action
	b := a.rates[k]
	if b.until <= now {
		b = bucket{0, now + 60000}
	}
	b.n++
	a.rates[k] = b
	if len(a.rates) > 2048 {
		for k, v := range a.rates {
			if v.until <= now {
				delete(a.rates, k)
			}
		}
	}
	return b.n <= n && len(a.rates) <= 4096
}
func (a *Sessions) admitPassword(author bool) (func(), error) {
	q := a.readers
	if author {
		q = a.authors
	}
	deadline := time.Now().Add(900 * time.Millisecond)
	select {
	case q <- struct{}{}:
	default:
		// Keep a small, time-bounded wait list for normal reader bursts. Neither
		// the password parameters nor the independent author pool are reduced.
		if author {
			return nil, limited
		}
		select {
		case a.waiting <- struct{}{}:
		default:
			return nil, limited
		}
		timer := time.NewTimer(900 * time.Millisecond)
		select {
		case q <- struct{}{}:
			timer.Stop()
			<-a.waiting
		case <-timer.C:
			<-a.waiting
			return nil, limited
		}
	}
	if author {
		a.priority.Lock()
		if a.quiet == nil {
			a.quiet = make(chan struct{})
		}
		a.priority.Unlock()
		return func() {
			a.priority.Lock()
			<-q
			if len(q) == 0 {
				close(a.quiet)
				a.quiet = nil
			}
			a.priority.Unlock()
		}, nil
	}
	// Preserve the bounded queue, independent owner pool and Argon2 cost. While
	// author verification runs, allow existing readers to finish but do not let
	// new memory-intensive reader checks race an urgent withdrawal.
	for {
		a.priority.Lock()
		done := a.quiet
		a.priority.Unlock()
		if done == nil {
			break
		}
		timer := time.NewTimer(time.Until(deadline))
		select {
		case <-done:
			timer.Stop()
		case <-timer.C:
			<-q
			return nil, limited
		}
	}
	return func() { <-q }, nil
}
func (a *Sessions) password(secret, stored string, author bool) (string, error) {
	if len(secret) > 256 || len(secret) < 1 {
		return "", authFailed
	}
	release, x := a.admitPassword(author)
	if x != nil {
		return "", x
	}
	defer release()
	if a.small {
		// One trim after a quiet period, never a timer per request.
		defer func() { a.trimAt.Store(time.Now().Add(3 * time.Second).UnixNano()) }()
	}
	salt := randBytes(16)
	if stored != "" {
		if len(stored) != 96 {
			return "", authFailed
		}
		var err error
		salt, err = hex.DecodeString(stored[:32])
		if err != nil {
			return "", authFailed
		}
	}
	result := hex.EncodeToString(salt) + hex.EncodeToString(argon2.IDKey([]byte(secret), salt, 3, 65536, 2, 32))
	if stored != "" && !same(result, stored) {
		return "", authFailed
	}
	return result, nil
}
func same(a, b string) bool { return a != "" && subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1 }
func (a *Sessions) issue(w http.ResponseWriter, s *State, actor string, gen, now int64) {
	name := "lantern"
	path := "/api/"
	age := 43200
	if actor != "author" {
		name += "_" + actor
		path = "/s/" + strings.TrimPrefix(s.Dest[actor].URL, s.Settings.Base+"s/")
		age = 14400
	}
	token := id() + id()
	a.Lock()
	for k, x := range a.tokens {
		if x.Until <= now {
			delete(a.tokens, k)
		}
	}
	a.tokens[sum([]byte(token))] = Session{actor, gen, now + int64(age)*1000, s.Recovery}
	a.Unlock()
	http.SetCookie(w, &http.Cookie{Name: name, Value: token, Path: path, MaxAge: age, HttpOnly: true, Secure: strings.HasPrefix(s.Settings.Base, "https:"), SameSite: http.SameSiteStrictMode})
}
func (a *Sessions) cookie(r *http.Request, s *State, actor string, gen, now int64) int64 {
	name := "lantern"
	if actor != "author" {
		name += "_" + actor
	}
	c, err := r.Cookie(name)
	if err != nil {
		return 0
	}
	a.Lock()
	defer a.Unlock()
	key := sum([]byte(c.Value))
	x := a.tokens[key]
	if actor == "author" && x.Actor == "" {
		x = s.Auth.Trusted[key]
	}
	if x.Actor == actor && x.Generation == gen && x.Recovery == s.Recovery && now < x.Until {
		return x.Until
	}
	return 0
}
func (a *Sessions) logout(r *http.Request) {
	if c, err := r.Cookie("lantern"); err == nil {
		a.Lock()
		delete(a.tokens, sum([]byte(c.Value)))
		a.Unlock()
	}
}

type Principal struct {
	ID                          string
	Generation, Until, Recovery int64
}

func (p Principal) check(s *State, n int64) error {
	if p.Until <= n || p.Recovery != s.Recovery {
		return authFailed
	}
	if p.ID == "author" {
		if p.Generation != s.Auth.Generation {
			return authFailed
		}
		return nil
	}
	d := s.Devices[p.ID]
	if d == nil || d.Status != "active" || d.Generation != p.Generation || d.Until <= n {
		return authFailed
	}
	return nil
}
func (e *Engine) principal(r *http.Request, v View, n int64, admin bool) (Principal, error) {
	s := v.S
	if admin {
		until := e.auth.cookie(r, s, "author", s.Auth.Generation, n)
		if until > 0 {
			return Principal{"author", s.Auth.Generation, until, s.Recovery}, nil
		}
		return Principal{}, authFailed
	}
	d := s.Devices[r.Header.Get("X-Device")]
	if d == nil || d.Status != "active" || d.Until <= n || !same(d.Proof, sum([]byte(r.Header.Get("X-Proof")))) {
		return Principal{}, authFailed
	}
	for _, b := range v.Stops {
		if b.Kind == "device" && (b.Actor == d.ID || b.Actor == "*") {
			return Principal{}, authFailed
		}
	}
	e.auth.Lock()
	e.auth.online[d.ID] = n
	e.auth.Unlock()
	return Principal{d.ID, d.Generation, d.Until, s.Recovery}, nil
}

type Login struct {
	Action, Password, Proof, Name, Zone, Code, Device, Requested string
	Remember                                                     bool
}

func (e *Engine) identity(w http.ResponseWriter, r *http.Request, l Login) (any, error) {
	v, n, err := e.read()
	if err != nil {
		return nil, err
	}
	s := v.S
	switch l.Action {
	case "login":
		if !e.auth.limit(r, "login", 12) || s.Auth.Login == "" {
			return nil, authFailed
		}
		if _, err = e.auth.password(l.Password, s.Auth.Login, true); err != nil {
			return nil, err
		}
		if !e.allow(v, 0) {
			return nil, conflict
		}
		if l.Remember {
			if err := e.remember(w, r, s); err != nil {
				return nil, err
			}
		} else {
			if err := e.forget(r, s); err != nil {
				return nil, err
			}
			e.auth.issue(w, s, "author", s.Auth.Generation, n)
		}
		return M{"OK": true}, nil
	case "claim", "recover", "draft", "resume":
		if !e.auth.limit(r, "proof", 15) {
			return nil, limited
		}
		recover := l.Action == "recover"
		proof := s.Auth.Claim
		if recover {
			proof = s.Auth.Recovery
		} else if s.Auth.Login != "" || n >= s.Auth.ClaimUntil {
			return nil, authFailed
		}
		if !same(sum([]byte(l.Proof)), proof) {
			return nil, authFailed
		}
		if l.Action == "resume" {
			return M{"Draft": s.Auth.Draft, "Base": s.Settings.Base, "BackupMode": e.mode()}, nil
		}
		if !recover {
			if _, x := time.LoadLocation(l.Zone); x != nil || l.Zone == "" || strings.TrimSpace(l.Name) == "" || len(l.Name) > 160 {
				return nil, invalid
			}
		}
		var hashed string
		if l.Action != "draft" {
			if len(l.Password) < 12 {
				return nil, &fault{422, "password", "登录口令至少需要 12 个字符。"}
			}
			hashed, err = e.auth.password(l.Password, "", true)
			if err != nil {
				return nil, err
			}
		}
		recovery := id() + id()
		var gen int64
		err = e.write(Change{Action: l.Action, Apply: func(next *State, t int64) error {
			if next.Auth.Generation != s.Auth.Generation || !recover && t >= next.Auth.ClaimUntil {
				return authFailed
			}
			if !recover {
				settings := next.Settings
				settings.Name = l.Name
				settings.Zone = l.Zone
				if l.Action == "draft" {
					next.Auth.Draft = &settings
					return nil
				}
				next.Settings = settings
			} else {
				next.Recovery++
				for _, d := range next.Devices {
					if d.Status != "revoked" {
						d.Status = "paused"
						d.Generation++
					}
				}
				for _, d := range next.Dest {
					d.pause()
				}
			}
			gen = next.Auth.Generation + 1
			next.Auth = Credentials{Login: hashed, Recovery: sum([]byte(recovery)), Generation: gen}
			next.event(t, "author", "", l.Action, "", "ok", 0)
			return nil
		}})
		if err != nil {
			return nil, err
		}
		if l.Action == "draft" {
			return M{"Saved": true}, nil
		}
		os.Remove(filepath.Join(e.Guard, "claim"))
		state, at, x := e.read()
		if x != nil {
			return nil, x
		}
		e.auth.issue(w, state.S, "author", gen, at)
		return M{"Recovery": recovery}, nil
	case "pair":
		if !e.auth.limit(r, "pair", 8) {
			return nil, limited
		}
		if s.Auth.Login == "" || strings.TrimSpace(l.Name) == "" || len(l.Name) > 96 || len(l.Proof) < 32 || len(l.Proof) > 160 {
			return nil, invalid
		}
		if l.Requested != "" && !documentID.MatchString(l.Requested) {
			return nil, invalid
		}
		dev := &Device{Requested: l.Requested, ID: id(), Name: l.Name, Proof: sum([]byte(l.Proof)), Status: "pending", Code: strings.ToUpper(id()[:8]), Origin: s.Install, Created: n, Until: n + 600000, Generation: 1, Grants: map[string]Grant{}}
		err = e.write(Change{Action: "pair", Apply: func(s *State, t int64) error { s.Devices[dev.ID] = dev; return nil }})
		return M{"Device": dev.ID, "Code": dev.Code, "Platform": s.Settings.Name, "Until": dev.Until}, err
	case "check":
		d := s.Devices[l.Device]
		if d == nil || !same(sum([]byte(l.Proof)), d.Proof) || d.Until <= n {
			return nil, authFailed
		}
		return M{"Status": d.Status, "Until": d.Until}, nil
	}
	return nil, invalid
}
