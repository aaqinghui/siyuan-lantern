package main

import (
	"bytes"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// The same A is withdrawn once for all six shares. The content of B, its
// cookie and its unique file must survive. A later blog approval cannot
// resurrect an old collection or make C point across destinations.
func TestProtectedCollectionContinuity(t *testing.T) {
	for _, required := range []bool{false, true} {
		label := "optional"
		if required {
			label = "required"
		}
		t.Run(label, func(t *testing.T) {
			e := testEngine(t)
			p := author(e)
			a, b, c := sample("A", "青禾专用词"), sample("B", "暮雪专用词"), sample("C", "嵌入页 [[ref:0]]")
			c.Refs = []Reference{{Source: "A", Required: required}}
			type collection struct {
				d              *Destination
				pw             string
				cookie         *http.Cookie
				assetA, assetB string
			}
			open := func(d *Destination, pw string, want int) *http.Cookie {
				t.Helper()
				req := httptest.NewRequest("POST", d.URL, strings.NewReader("password="+pw))
				req.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
				req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
				w := httptest.NewRecorder()
				e.ServeHTTP(w, req)
				if w.Code != want {
					e.gate.Lock()
					uncertain := e.failed
					ahead := e.lower - nowMS()
					e.gate.Unlock()
					t.Fatalf("password check %d want %d, continuity lock=%v, time floor minus wall=%dms", w.Code, want, uncertain, ahead)
				}
				if want == 303 {
					return w.Result().Cookies()[0]
				}
				return nil
			}
			read := func(cookie *http.Cookie, url string, code int, yes, no string) {
				t.Helper()
				req := httptest.NewRequest("GET", url, nil)
				if cookie != nil {
					req.AddCookie(cookie)
				}
				w := httptest.NewRecorder()
				e.ServeHTTP(w, req)
				if w.Code != code || !strings.Contains(w.Body.String(), yes) || no != "" && strings.Contains(w.Body.String(), no) || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
					t.Fatalf("controlled read %d want %d, has wanted=%v leaked=%v", w.Code, code, strings.Contains(w.Body.String(), yes), no != "" && strings.Contains(w.Body.String(), no))
				}
			}
			// Prepare actual uploads so previews, inline images, thumbnail grants,
			// downloads and the indexed summary all share the approved candidate.
			publish := func(intent Intent, docs ...Material) *Destination {
				t.Helper()
				intent.Root = "book"
				intent.Kind = "book"
				var img bytes.Buffer
				pixel := image.NewRGBA(image.Rect(0, 0, 2, 2))
				pixel.Set(0, 0, color.RGBA{G: 128, A: 255})
				must(t, png.Encode(&img, pixel))
				uploads := map[string][]byte{}
				for j := range docs {
					piece := &docs[j]
					intent.Sources = append(intent.Sources, piece.Source)
					if piece.Source == "C" {
						continue
					}
					for _, f := range []struct {
						name string
						data []byte
					}{{"附件" + piece.Source + ".txt", []byte("独立附件" + piece.Source)}, {"图" + piece.Source + ".png", img.Bytes()}} {
						h := sum(f.data)
						uploads[h] = f.data
						piece.Files = append(piece.Files, Upload{Name: f.name, Hash: h, Size: int64(len(f.data))})
					}
					piece.Markdown += " [[file:0]] [[file:1]]"
					piece.Cover = "1"
					piece.Summary = "独立摘要" + piece.Source
				}
				op := id()
				start := sendAction(t, e, p, Request{Action: "begin", Intent: intent, ID: op})
				for h, b := range uploads {
					req := httptest.NewRequest("POST", "/?op="+op+"&part=0&hash="+h, bytes.NewReader(b))
					_, x := e.upload(p, req)
					must(t, x)
				}
				staged := sendAction(t, e, p, Request{Action: "stage", ID: op, Confirm: start["Confirm"].(string), Docs: docs})
				done := sendAction(t, e, p, Request{Action: "commit", ID: op, Confirm: staged["Confirm"].(string)})
				return state(e).Dest[done["Target"].(string)]
			}
			admin := httptest.NewRecorder()
			e.auth.issue(admin, state(e), "author", p.Generation, nowMS())
			preview := func(target, src string, want int, allow, block string) {
				t.Helper()
				r := httptest.NewRequest("POST", e.Base+"api/v1/admin/action", bytes.NewReader(encode(Request{Action: "preview", Target: target, Source: src})))
				r.AddCookie(admin.Result().Cookies()[0])
				r.Header.Set("Origin", strings.TrimSuffix(e.Base, "/"))
				r.Header.Set("X-Lantern", "1")
				w := httptest.NewRecorder()
				e.ServeHTTP(w, r)
				if w.Code != want || !strings.Contains(w.Body.String(), allow) || block != "" && strings.Contains(w.Body.String(), block) {
					t.Fatalf("author preview %d want %d allowed=%t", w.Code, want, strings.Contains(w.Body.String(), allow))
				}
			}
			protectedFile := func(cookie *http.Cookie, u string, want int) {
				t.Helper()
				for _, method := range []string{"GET", "HEAD"} {
					r := httptest.NewRequest(method, u, nil)
					if cookie != nil {
						r.AddCookie(cookie)
					}
					r.Header.Set("Range", "bytes=0-1")
					r.Header.Set("If-None-Match", "*")
					w := httptest.NewRecorder()
					e.ServeHTTP(w, r)
					if w.Code != want || !strings.Contains(w.Header().Get("Cache-Control"), "no-store") {
						t.Fatalf("protected file %s returned %d want %d", method, w.Code, want)
					}
					if want != 206 && (w.Header().Get("Content-Range") != "" || w.Header().Get("Content-Disposition") != "") {
						t.Fatal("disclosed attachment metadata")
					}
				}
			}
			type retired struct {
				target string
				cookie *http.Cookie
				URLs   []string
			}
			var oldLinks []retired
			var active []collection
			for _, follow := range []bool{false, true} {
				for _, single := range []bool{false, true} {
					pw := id()
					only := publish(Intent{Target: "new", Follow: follow, Single: single, Password: pw, Duration: 3600000}, a)
					oldCookie := open(only, pw, 303)
					urls := []string{only.URL, only.pageURL(only.Pages["A"]), only.URL + "search?q=青禾专用词"}
					image := only.Pages["A"].Assets[1]
					for _, purpose := range []string{"view", "thumb", "download"} {
						addr := filePath(only, image, purpose)
						protectedFile(oldCookie, addr, 206)
						urls = append(urls, addr)
					}
					urls = append(urls, filePath(only, only.Pages["A"].Assets[0], "download"))
					oldLinks = append(oldLinks, retired{only.ID, oldCookie, urls})
					read(oldCookie, urls[1], 200, "青禾专用词", "")
					preview(only.ID, "A", 200, "青禾专用词", "")
				}
				pw := id()
				d := publish(Intent{Target: "new", Follow: follow, Password: pw, Duration: 86400000}, a, b, c)
				d = change(t, e, d, Request{Action: "shareSettings", Follow: follow, Home: "A"})
				preview(d.ID, "A", 200, "青禾专用词", "")
				preview(d.ID, "B", 200, "暮雪专用词", "")
				preview(d.ID, "C", 200, "合成A", "未公开引用")
				d = state(e).Dest[d.ID]
				cookie := open(d, pw, 303)
				read(cookie, d.URL, 200, "青禾专用词", "")
				read(cookie, d.pageURL(d.Pages["C"]), 200, "合成A", "未公开引用")
				ca, cb := filePath(d, d.Pages["A"].Assets[0], "download"), filePath(d, d.Pages["B"].Assets[0], "download")
				read(cookie, ca, 200, "独立附件A", "")
				read(cookie, cb, 200, "独立附件B", "")
				active = append(active, collection{d, pw, cookie, ca, cb})
			}
			pending := stagePages(t, e, p, Intent{Target: "new", Single: true}, a)
			outcome := sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Terminate: true})
			if required != (outcome["State"] == "pending_review") {
				t.Fatal("wrong dependency state")
			}
			check := func(afterReview bool) {
				for _, closed := range oldLinks {
					preview(closed.target, "A", 404, "", "青禾专用词")
					for _, u := range closed.URLs {
						read(nil, u, 404, "", "青禾专用词")
						read(closed.cookie, u, 404, "", "青禾专用词")
						if strings.Contains(u, "/file/") {
							protectedFile(closed.cookie, u, 404)
						}
					}
				}
				for j, entry := range active {
					prev := entry.d
					d := state(e).Dest[prev.ID]
					if d.Status != "live" || d.URL != prev.URL || d.Deadline != prev.Deadline || d.Password != prev.Password || d.Session != prev.Session || d.Home != "" || d.Follow != prev.Follow || d.Pages["A"] != nil {
						t.Fatal("unrelated session, URL, mode or deadline changed")
					}
					preview(d.ID, "A", 404, "", "青禾专用词")
					preview(d.ID, "B", 200, "暮雪专用词", "青禾专用词")
					if required && !afterReview {
						preview(d.ID, "C", 404, "", "嵌入页")
					} else if required {
						preview(d.ID, "C", 200, "安全复核", "合成A")
					} else {
						preview(d.ID, "C", 200, "未公开引用", "合成A")
					}
					for _, u := range []string{d.URL, d.URL + "search?q=青禾专用词", prev.pageURL(prev.Pages["A"]), prev.pageURL(prev.Pages["B"]), entry.assetA, entry.assetB} {
						read(nil, u, 401, "验证访问密码", "合成B")
					}
					read(nil, d.URL, 401, "验证访问密码", "合成B")
					read(active[1-j].cookie, d.pageURL(d.Pages["B"]), 401, "验证访问密码", "暮雪专用词")
					open(d, active[1-j].pw, 401)
					for _, cookie := range []*http.Cookie{entry.cookie, open(d, entry.pw, 303)} {
						read(cookie, d.URL, 200, "合成B", "合成A")
						read(cookie, prev.pageURL(prev.Pages["A"]), 404, "", "青禾专用词")
						read(cookie, prev.pageURL(prev.Pages["B"]), 200, "暮雪专用词", "青禾专用词")
						read(cookie, entry.assetA, 404, "", "独立附件A")
						read(cookie, entry.assetB, 200, "独立附件B", "独立附件A")
						read(cookie, d.URL+"search?q=青禾专用词", 200, "0 篇结果", "合成A")
						read(cookie, d.URL+"search?q=暮雪专用词", 200, "1 篇结果", "合成A")
						for _, purpose := range []string{"thumb", "view", "download"} {
							a := filePath(prev, prev.Pages["A"].Assets[1], purpose)
							b := filePath(prev, prev.Pages["B"].Assets[1], purpose)
							protectedFile(cookie, a, 404)
							protectedFile(nil, a, 401)
							protectedFile(cookie, b, 206)
						}
						read(cookie, d.URL+"feed", 404, "", "独立摘要A")
						read(cookie, d.URL+"sitemap", 404, "", "合成A")
						read(cookie, d.URL, 200, "独立摘要B", "独立摘要A")
						url := prev.pageURL(prev.Pages["C"])
						switch {
						case required && !afterReview:
							read(cookie, url, 404, "", "嵌入页")
						case required:
							read(cookie, url, 200, "安全复核", "合成A")
						default:
							read(cookie, url, 200, "未公开引用", "合成A")
						}
					}
				}
				if sendAction(t, e, p, pending)["State"] != "blocked" {
					t.Fatal("old operation revived")
				}
			}
			check(false)
			if required {
				for _, entry := range active {
					publishDocs(t, e, Intent{Target: entry.d.ID}, sample("C", "安全复核"))
				}
				must(t, e.verifyWithdrawal(p, outcome["ID"].(string)))
			}
			blog := live(t, e, "blog", "fresh")
			blog = publishDocs(t, e, Intent{Target: blog.ID}, a)
			status(t, e, blog.pageURL(blog.Pages["A"]), 200, "青禾专用词", "")
			check(true)
			t.Log(fmt.Sprintf("six-link matrix %s: original, fresh, anonymous, author; deep links, references, image/thumbnail/download, HEAD, Range, metadata, search and blog-only republication", label))
		})
	}
}
