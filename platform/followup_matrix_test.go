package main

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

func TestRetainRequiredPerDestination(t *testing.T) {
	e := testEngine(t)
	a := sample("Target", "引用目标")
	a.Blocks = []string{"Paragraph"}
	a.Snippets = map[string]string{"Paragraph": "引用目标"}
	for _, block := range []string{"", "Paragraph"} {
		for _, necessary := range []bool{true, false} {
			d := live(t, e, "wiki", "ref-"+id()[:7])
			c := sample("Dependent", "初稿 [[ref:0]]")
			c.Refs = []Reference{{Source: a.Source, Block: block, Required: necessary}}
			d = publishDocs(t, e, Intent{Target: d.ID}, a, c)
			actor := grantDevice(t, e, d.ID, "view", "preview", "update")
			before := d.Pages[c.Source]
			c.Refs[0].Required = false
			c.Edits = []string{}
			i := Intent{Target: d.ID, Root: c.Source, Kind: "doc"}
			cmd := stagePages(t, e, actor, i, c)
			view := sendAction(t, e, actor, Request{Action: "query", ID: cmd.ID})
			page := view["Pages"].([]M)[0]
			relation := page["Relationships"].([]M)[0]
			if page["Change"] != "无变化" || relation["Required"] != necessary || relation["Downgraded"] != false || relation["Title"] != a.Title || relation["Block"] != (block != "") {
				t.Fatal("unchanged relation not retained in preview")
			}
			if sendAction(t, e, actor, cmd)["State"] != "unchanged" {
				t.Fatal("identical edit created a version")
			}
			c.Markdown = "只改正文 [[ref:0]]"
			sendAction(t, e, actor, stagePages(t, e, actor, i, c))
			d = state(e).Dest[d.ID]
			after := d.Pages[c.Source]
			if after.Version != before.Version+1 || after.Refs[0].Required != necessary {
				t.Fatal("body edit changed dependency")
			}
			d = change(t, e, d, Request{Action: "remove", Sources: []string{a.Source}})
			if necessary {
				status(t, e, d.pageURL(after), 404, "", "只改正文")
			} else {
				status(t, e, d.pageURL(after), 200, "未公开引用", "引用目标")
			}
		}
	}
	d := live(t, e, "wiki", "relax")
	c := sample("Dependent", "内容 [[ref:0]]")
	c.Refs = []Reference{{Source: a.Source, Required: true}}
	d = publishDocs(t, e, Intent{Target: d.ID}, a, c)
	required := requiredRefs(d.Pages[c.Source])
	i := Intent{Target: d.ID, Root: c.Source, Kind: "doc"}
	c.Refs[0].Required = false
	for _, bad := range [][]string{{"wrong"}, {required[0], required[0]}} {
		c.RelaxRefs = bad
		if x := mergeReview(d, i, c, &Doc{Refs: slices.Clone(c.Refs)}); x == nil {
			t.Fatal("invalid downgrade accepted")
		}
	}
	c.RelaxRefs = required
	if x := mergeReview(d, Intent{Auto: true}, c, &Doc{Refs: slices.Clone(c.Refs)}); x == nil {
		t.Fatal("automatic downgrade accepted")
	}
	cmd := stagePages(t, e, author(e), i, c)
	stateView := sendAction(t, e, author(e), Request{Action: "query", ID: cmd.ID})
	if !stateView["Pages"].([]M)[0]["Relationships"].([]M)[0]["Downgraded"].(bool) {
		t.Fatal("downgrade has no impact statement")
	}
	sendAction(t, e, author(e), cmd)
	d = change(t, e, d, Request{Action: "remove", Sources: []string{a.Source}})
	status(t, e, d.pageURL(d.Pages[c.Source]), 200, "未公开引用", "引用目标")
	t.Log("doc and block identity retained independently, unchanged stays unchanged, body-only edit and target withdrawal hold required page, explicit scoped relaxation preserves the rest")
}

// For each transition use a fresh store and the same, previously readable
// URLs throughout. Test the HTTP handlers and real password cookies. A stopped
// site retains the author's current draft view; it has no visitor projection.
func TestTransitionExitMatrix(t *testing.T) {
	for _, action := range []string{"password", "member", "article", "stop", "withdraw"} {
		t.Run(action, func(t *testing.T) {
			e := testEngine(t)
			p := author(e)
			password, newPassword := id(), id()
			var oldCookie *http.Cookie
			authorize := func(d *Destination, pw string, code int) *http.Cookie {
				t.Helper()
				r := httptest.NewRequest("POST", d.URL, strings.NewReader("password="+pw))
				r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
				r.Header.Set("Content-Type", "application/x-www-form-urlencoded")
				w := httptest.NewRecorder()
				e.ServeHTTP(w, r)
				if w.Code != code {
					t.Fatalf("login got %d, want %d", w.Code, code)
				}
				if code == 303 {
					return w.Result().Cookies()[0]
				}
				return nil
			}
			admin := httptest.NewRecorder()
			e.auth.issue(admin, state(e), "author", p.Generation, nowMS())
			preview := func(dest, src string, code int, yes, no string) {
				t.Helper()
				r := httptest.NewRequest("POST", e.Base+"api/v1/admin/action", bytes.NewReader(encode(Request{Action: "preview", Target: dest, Source: src})))
				r.Header.Set("X-Lantern", "1")
				r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
				r.AddCookie(admin.Result().Cookies()[0])
				w := httptest.NewRecorder()
				e.ServeHTTP(w, r)
				if w.Code != code || !strings.Contains(w.Body.String(), yes) || no != "" && strings.Contains(w.Body.String(), no) || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
					t.Fatalf("author preview %s got %d want %d", src, w.Code, code)
				}
			}
			type record struct {
				d                                                                          *Destination
				canonical, legacy, neighbor, dependent, view, thumb, download, independent string
			}
			publish := func(share bool) record {
				i := Intent{Target: "new", Kind: "book", Root: "book", Password: password, Duration: 3600000}
				if !share {
					blog := live(t, e, "blog", "turn")
					blog = change(t, e, blog, Request{Action: "editSite", URL: blog.URL, Name: blog.Name, Policy: Policy{"on", "on", "on"}})
					i = Intent{Target: blog.ID, Kind: "book", Root: "book"}
				}
				a := sample("A", "琥珀独有正文 [[file:0]]")
				a.Title = "琥珀独有标题"
				a.Alias = "retired"
				a.Summary = "琥珀独有摘要"
				a.Tags = []string{"珠链"}
				a.Cover = "0"
				command, _ := uploadReview(t, e, p, i, a, 11)
				target := sendAction(t, e, p, command)["Target"].(string)
				d := state(e).Dest[target]
				previous := d.pageURL(d.Pages["A"])
				d = change(t, e, d, Request{Action: "article", Source: "A", Alias: "renamed", Keep: true, Approved: true})
				b := sample("B", "竹影独立正文 [[file:0]]")
				b.Summary = "竹影独立摘要"
				b.Order = 1
				cmd, _ := uploadReview(t, e, p, Intent{Target: target, Kind: "book", Root: "book"}, b, 230)
				sendAction(t, e, p, cmd)
				c := sample("C", "留下正文 [[ref:0]]")
				c.Order = 2
				c.Refs = []Reference{{Source: "A"}}
				d = publishDocs(t, e, Intent{Target: target}, c)
				img := d.Pages["A"].Assets[0]
				return record{d, d.pageURL(d.Pages["A"]), previous, d.pageURL(d.Pages["B"]), d.pageURL(d.Pages["C"]), filePath(d, img, "view"), filePath(d, img, "thumb"), filePath(d, img, "download"), filePath(d, d.Pages["B"].Assets[0], "download")}
			}
			share, site := publish(true), publish(false)
			unrelated := publishDocs(t, e, Intent{Target: "new", Single: true}, sample("Standalone", "无关独立分享"))
			oldCookie = authorize(share.d, password, 303)
			requests := 0
			verify := func(entry record, cookie *http.Cookie, mode string) {
				t.Helper()
				share := entry.d.share()
				blocked := mode == "locked" || mode == "stopped"
				removed := mode == "removed"
				url := entry.d.URL
				probe := func(method, path string, code int, yes, no string, partial bool) string {
					t.Helper()
					requests++
					r := httptest.NewRequest(method, path, nil)
					if cookie != nil {
						r.AddCookie(cookie)
					}
					r.Header.Set("If-None-Match", "*")
					if partial {
						r.Header.Set("Range", "bytes=0-1")
					}
					w := httptest.NewRecorder()
					e.ServeHTTP(w, r)
					if mode == "locked" {
						code = 401
					} else if mode == "stopped" {
						code = 404
					}
					if blocked || removed && code == 404 {
						yes = ""
						no = "琥珀独有"
					}
					if method == "HEAD" {
						yes = ""
					}
					body := w.Body.String()
					if w.Code != code || !strings.Contains(body, yes) || no != "" && strings.Contains(body, no) || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
						t.Fatalf("%s share=%v path=%s status=%d want=%d expected=%v forbidden=%v", mode, share, strings.TrimPrefix(path, url), w.Code, code, strings.Contains(body, yes), no != "" && strings.Contains(body, no))
					}
					if code >= 400 && (w.Header().Get("Content-Range") != "" || w.Header().Get("Content-Disposition") != "" || w.Header().Get("Location") != "" || strings.Contains(body, entry.thumb) || strings.Contains(body, entry.canonical) || strings.Contains(body, "竹影独立正文")) {
						t.Fatal("closed route leaked derived content or headers")
					}
					if code == 302 && w.Header().Get("Location") != entry.canonical {
						t.Fatal("wrong alias destination")
					}
					return body
				}
				get := func(path string, code int, yes, no string) string {
					t.Helper()
					return probe("GET", path, code, yes, no, false)
				}
				page, alias, file := 200, 302, 206
				text, negative, count := "琥珀独有摘要", "", "1 篇结果"
				if removed {
					page, alias, file = 404, 404, 404
					text, negative, count = "竹影独立摘要", "琥珀独有", "0 篇结果"
				}
				home := get(url, 200, text, negative)
				article := get(entry.canonical, page, "琥珀独有正文", "")
				get(entry.legacy, alias, "", "")
				get(entry.neighbor, 200, "竹影独立正文", negative)
				reference := "琥珀独有标题"
				if removed {
					reference = "未公开引用"
				}
				get(entry.dependent, 200, reference, negative)
				result := get(url+"search?q=琥珀独有正文", 200, count, "")
				tags := get(url+"search?tag=珠链", 200, count, "")
				if !blocked {
					for _, v := range []string{home, result, tags} {
						for _, mark := range []string{"琥珀独有摘要", entry.canonical, entry.thumb} {
							if strings.Contains(v, mark) == removed {
								t.Fatalf("incorrect listing/search/thumbnail projection for %s share=%v", mode, share)
							}
						}
					}
					if strings.Contains(home, "<option value=\"琥珀独有标题\"") == removed {
						t.Fatal("stale suggestion")
					}
					if !removed && (!strings.Contains(article, "引用此页") || !strings.Contains(article, entry.view)) {
						t.Fatal("missing reference or image baseline")
					}
					if strings.Contains(article, "og:title") != (!removed && !share) {
						t.Fatal("incorrect preview cards")
					}
				}
				for _, u := range []string{entry.view, entry.thumb, entry.download} {
					for _, method := range []string{"GET", "HEAD"} {
						probe(method, u, file, "", "", true)
					}
				}
				probe("GET", entry.independent, 206, "", "", true)
				for _, path := range []string{"sitemap", "feed"} {
					code := 200
					if share {
						code = 404
					}
					body := get(url+path, code, "", negative)
					if !share && !blocked && strings.Contains(body, entry.canonical) == removed {
						t.Fatal("feed or sitemap projection")
					}
				}
			}
			verify(share, oldCookie, "live")
			verify(site, nil, "live")
			for _, x := range []record{share, site} {
				preview(x.d.ID, "A", 200, "琥珀独有正文", "")
				preview(x.d.ID, "C", 200, "琥珀独有标题", "")
			}
			switch action {
			case "password":
				change(t, e, share.d, Request{Action: "protect", Mode: "password", Password: newPassword})
			case "member":
				change(t, e, share.d, Request{Action: "remove", Sources: []string{"A"}})
			case "article":
				change(t, e, site.d, Request{Action: "remove", Sources: []string{"A"}})
			case "stop":
				change(t, e, site.d, Request{Action: "stop"})
			case "withdraw":
				sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Terminate: true})
			}
			shareMode, siteMode := "live", "live"
			if action == "member" || action == "withdraw" {
				shareMode = "removed"
			}
			if action == "article" || action == "withdraw" {
				siteMode = "removed"
			}
			if action == "stop" {
				siteMode = "stopped"
			}
			oldMode := shareMode
			if action == "password" {
				oldMode = "locked"
				authorize(share.d, password, 401)
				password = newPassword
			}
			verify(share, oldCookie, oldMode)
			verify(share, nil, "locked")
			fresh := authorize(share.d, password, 303)
			verify(share, fresh, shareMode)
			for _, visitor := range []*http.Cookie{oldCookie, nil, fresh} {
				verify(site, visitor, siteMode)
			}
			for _, entry := range []record{share, site} {
				revoked := action == "withdraw" || action == "member" && entry.d.share() || action == "article" && !entry.d.share()
				preview(entry.d.ID, "B", 200, "竹影独立正文", "琥珀独有正文")
				if revoked {
					preview(entry.d.ID, "A", 404, "", "琥珀独有")
					preview(entry.d.ID, "C", 200, "未公开引用", "琥珀独有")
				} else {
					preview(entry.d.ID, "A", 200, "琥珀独有正文", "")
					preview(entry.d.ID, "C", 200, "琥珀独有标题", "")
				}
			}
			status(t, e, unrelated.URL, 200, "无关独立分享", "琥珀独有")
			t.Logf("%s: %d pre/post visitor probes plus author preview, old/fresh/anonymous and independent control; listing, search, tags, suggestions, alias, deep links, neighbors, references, cards, view/thumbnail/download, HEAD/Range, feed and sitemap", action, requests)
		})
	}
}
