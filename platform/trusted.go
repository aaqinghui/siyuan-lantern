package main

import (
	"net/http"
	"regexp"
	"strings"
)

const trustedAge = 30 * 24 * 60 * 60

var documentID = regexp.MustCompile("^[0-9]{14}-[a-z0-9]{7}$")

// A nonempty Members list makes this grant fail closed on older servers.
// It never confers access to descendants, previous links, sync or observation.
func singleGrant(source string, epoch int64) Grant {
	return Grant{Rights: []string{"view", "preview", "create"}, Members: []string{source}, Epoch: epoch}
}
func (g Grant) singleGrant() bool {
	return len(g.Members) == 1 && documentID.MatchString(g.Members[0]) && len(g.Roots) == 0 && len(g.Blocked) == 0 && len(g.Rights) == 3 && g.has("view") && g.has("preview") && g.has("create")
}
func authorCookie(token string, s *State, age int) *http.Cookie {
	return &http.Cookie{Name: "lantern", Value: token, Path: "/api/", MaxAge: age, HttpOnly: true, Secure: strings.HasPrefix(s.Settings.Base, "https:"), SameSite: http.SameSiteStrictMode}
}
func browserKey(r *http.Request) string {
	if c, x := r.Cookie("lantern"); x == nil && c.Value != "" {
		return sum([]byte(c.Value))
	}
	return ""
}

// Only a verifier is persisted. It shares the platform's durable decision
// and recovery boundary. Backups strip Credentials in their entirety.
func (e *Engine) remember(w http.ResponseWriter, r *http.Request, s *State) error {
	token := id() + id()
	prev := browserKey(r)
	err := e.write(Change{Action: "remember", Actor: "author", Apply: func(next *State, t int64) error {
		if next.Auth.Generation != s.Auth.Generation || next.Recovery != s.Recovery {
			return authFailed
		}
		if next.Auth.Trusted == nil {
			next.Auth.Trusted = make(map[string]Session)
		}
		for k, v := range next.Auth.Trusted {
			if k == prev || v.Until <= t || v.Generation != s.Auth.Generation || v.Recovery != s.Recovery {
				delete(next.Auth.Trusted, k)
			}
		}
		if len(next.Auth.Trusted) >= 32 {
			return &fault{409, "limit", "信任的浏览器已达上限，请取消勾选后登录。"}
		}
		next.Auth.Trusted[sum([]byte(token))] = Session{"author", s.Auth.Generation, t + trustedAge*1000, s.Recovery}
		return nil
	}})
	if err != nil {
		return err
	}
	e.auth.logout(r)
	http.SetCookie(w, authorCookie(token, s, trustedAge))
	return nil
}
func (e *Engine) forget(r *http.Request, s *State) error {
	key := browserKey(r)
	if _, ok := s.Auth.Trusted[key]; ok {
		if err := e.write(Change{Action: "logout", Actor: "author", Apply: func(next *State, _ int64) error {
			delete(next.Auth.Trusted, key)
			return nil
		}}); err != nil {
			return err
		}
	}
	e.auth.logout(r)
	return nil
}
