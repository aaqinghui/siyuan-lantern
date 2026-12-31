package main

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

func TestTrustLifecycle(t *testing.T) {
	e := testEngine(t)
	pass := id()
	post := func(path string, body any, c *http.Cookie, want int) *http.Cookie {
		t.Helper()
		r := httptest.NewRequest("POST", e.Base+"api/v1/"+path, bytes.NewReader(encode(body)))
		r.Header.Set("X-Lantern", "1")
		r.Header.Set("Origin", e.Base[:len(e.Base)-1])
		if c != nil {
			r.AddCookie(c)
		}
		w := httptest.NewRecorder()
		e.ServeHTTP(w, r)
		if w.Code != want {
			t.Fatalf("%s status %d, want %d", path, w.Code, want)
		}
		cookies := w.Result().Cookies()
		if len(cookies) > 0 {
			return cookies[0]
		}
		return nil
	}
	claim, x := os.ReadFile(filepath.Join(e.Guard, "claim"))
	must(t, x)
	plain := post("identity", Login{Action: "claim", Proof: string(claim), Name: "本机", Zone: "Asia/Shanghai", Password: pass}, nil, 200)
	persistent := post("identity", Login{Action: "login", Password: pass, Remember: true}, nil, 200)
	if plain.MaxAge != 43200 || persistent.MaxAge != trustedAge || persistent.Path != "/api/" || !persistent.HttpOnly || persistent.SameSite != http.SameSiteStrictMode || !authorCookie("", &State{Settings: Settings{Base: "https://local.invalid/"}}, trustedAge).Secure {
		t.Fatal("cookie security or lifetime")
	}
	if bytes.Contains(encode(state(e)), []byte(persistent.Value)) || len(state(e).Auth.Trusted) != 1 {
		t.Fatal("unexpected browser verifier")
	}
	snapshot := Request{Action: "snapshot"}
	cfg := e.Config
	must(t, e.close())
	e, x = start(cfg, false)
	must(t, x)
	defer e.close()
	post("admin/action", snapshot, plain, 401)
	post("admin/action", snapshot, persistent, 200)
	post("admin/action", Request{ID: id(), Action: "device", Actor: id(), Mode: "active"}, persistent, 401)
	revoked := post("admin/action", Request{Action: "logout"}, persistent, 200)
	if revoked == nil || revoked.MaxAge >= 0 || len(state(e).Auth.Trusted) != 0 {
		t.Fatal("logout must expire and revoke")
	}
	post("admin/action", snapshot, persistent, 401)
	next := post("identity", Login{Action: "login", Password: pass, Remember: true}, nil, 200)
	other := post("identity", Login{Action: "login", Password: pass, Remember: true}, nil, 200)
	post("admin/action", Request{Action: "reset", ID: id(), Reauth: pass, Password: id()}, next, 200)
	post("admin/action", snapshot, next, 401)
	post("admin/action", snapshot, other, 401)
	if len(state(e).Auth.Trusted) != 0 {
		t.Fatal("reset must revoke every trust")
	}
}
func TestSingleShareBoundary(t *testing.T) {
	const doc = "20261201000000-xxxxxxx"
	const child = "20261201000001-xxxxxxx"
	e := testEngine(t)
	p := grantDevice(t, e, "new", "view", "preview", "create")
	s := copyState(state(e))
	s.Devices[p.ID].Grants["new"] = singleGrant(doc, 1)
	ok := Intent{Target: "new", Single: true, Kind: "doc", Root: doc, Sources: []string{doc}}
	allowed := func(i Intent) bool { return s.canPublish(&Operation{Actor: p.ID, Intent: i}, nowMS()) == nil }
	if !allowed(ok) {
		t.Fatal("single document grant rejected")
	}
	for _, field := range []string{"tree", "child", "book", "follow", "multiple", "notSingle", "remove", "automatic"} {
		i := ok
		switch field {
		case "tree", "book":
			i.Kind = field
		case "child":
			i.Root = child
			i.Sources = []string{child}
		case "follow":
			i.Follow = true
		case "multiple":
			i.Sources = []string{doc, child}
		case "notSingle":
			i.Single = false
		case "remove":
			i.Remove = []string{doc}
		case "automatic":
			i.Auto = true
		}
		if allowed(i) {
			t.Fatal("single grant broadened to", field)
		}
	}
}
