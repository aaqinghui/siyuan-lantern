package main

import (
	"bytes"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

func uploadReview(t *testing.T, e *Engine, p Principal, i Intent, m Material, pixel uint8) (Request, M) {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, 2, 2))
	img.Set(0, 0, color.RGBA{R: pixel, A: 255})
	var buf bytes.Buffer
	must(t, png.Encode(&buf, img))
	b := buf.Bytes()
	m.Files = []Upload{{Name: "封面.png", Size: int64(len(b)), Hash: sum(b)}}
	i.Sources = []string{m.Source}
	id := id()
	first := sendAction(t, e, p, Request{Action: "begin", ID: id, Intent: i})
	req := httptest.NewRequest("POST", "/?op="+id+"&part=0&hash="+m.Files[0].Hash, bytes.NewReader(b))
	_, x := e.upload(p, req)
	must(t, x)
	view := sendAction(t, e, p, Request{Action: "stage", ID: id, Confirm: first["Confirm"].(string), Docs: []Material{m}})
	return Request{Action: "commit", ID: id, Confirm: view["Confirm"].(string)}, view
}
func TestReviewSingleMemberPreservesDestination(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	for _, kind := range []string{"manual", "wiki"} {
		d := live(t, e, kind, "root"+kind)
		parent, prior, after := sample("Parent", "父文"), sample("Prior", "前一篇"), sample("After", "后一篇")
		for j, a := range []*Material{&prior, &after} {
			a.Parent = "Parent"
			a.Ancestors = []string{"book", "Parent"}
			a.Order = (j + 1) * 10
		}
		d = publishDocs(t, e, Intent{Target: d.ID}, parent, prior, after)
		doc := sample("Child", "第一稿 [[file:0]]")
		doc.Parent = "Parent"
		doc.Ancestors = []string{"book", "Parent"}
		doc.TitleFixed = true
		doc.Title = "公开" + kind
		doc.Summary = "摘要" + kind
		doc.Cover = "0"
		doc.Tags = []string{kind}
		doc.Order = 15
		doc.Alias = "guide"
		cmd, _ := uploadReview(t, e, p, Intent{Target: d.ID, Kind: "book", Root: "book"}, doc, 30)
		sendAction(t, e, p, cmd)
		d = state(e).Dest[d.ID]
		original := d.Pages["Child"]
		addr := d.pageURL(original)
		oldImage := filePath(d, original.Assets[0], "view")
		partial := sample("Child", doc.Markdown)
		partial.Ancestors = doc.Ancestors
		partial.Edits = []string{}
		partial.Order = 1
		partial.Stamp = "metadata-refresh"
		for _, intent := range []Intent{{Target: d.ID, Root: "Child", Kind: "doc"}, {Target: d.ID, Root: "book", Kind: "book"}} {
			noop, v := uploadReview(t, e, p, intent, partial, 30)
			entry := v["Pages"].([]M)[0]
			if entry["Change"] != "无变化" || entry["BodyChanged"] != false || entry["Parent"] != "Parent" || entry["Alias"] != "guide" {
				t.Fatal("preview lost prior settings")
			}
			if sendAction(t, e, p, noop)["State"] != "unchanged" {
				t.Fatal("spurious version")
			}
			got := state(e).Dest[d.ID].Pages["Child"]
			if got.Version != 1 || got.Access != original.Access || !slices.Equal(got.Roots, []string{"book"}) || got.Assets[0].View != original.Assets[0].View {
				t.Fatal("changed identity or silently expanded scope")
			}
			status(t, e, oldImage, 200, "", "")
		}
		partial.Markdown = "第二稿 [[file:0]]"
		patch, _ := uploadReview(t, e, p, Intent{Target: d.ID, Kind: "doc", Root: "Child"}, partial, 30)
		sendAction(t, e, p, patch)
		d = state(e).Dest[d.ID]
		current := d.Pages["Child"]
		if current.Version != 2 || d.pageURL(current) != addr || current.Title != "公开"+kind || current.Summary != "摘要"+kind || current.Cover != "0" || current.Order != 15 || current.Parent != "Parent" || !slices.Equal(current.Tags, []string{kind}) {
			t.Fatal("wrong per-target fallback")
		}
		_, page := visit(e, addr)
		for _, marker := range []string{"第二稿", "合成Parent", "上一篇　" + link(d, d.Pages["Prior"]), "下一篇　" + link(d, d.Pages["After"])} {
			if !strings.Contains(page, marker) {
				t.Fatal("wrong manual hierarchy", marker)
			}
		}
		partial.Edits = []string{"cover", "title", "tags", "summary", "order"}
		change, view := uploadReview(t, e, p, Intent{Target: d.ID, Kind: "doc", Root: "Child"}, partial, 43)
		diff := view["Pages"].([]M)[0]
		if !strings.Contains(strings.Join(diff["FileChanges"].([]string), " "), "同名换件") || len(diff["PreviousFiles"].([]string)) != 1 {
			t.Fatal("missing difference")
		}
		sendAction(t, e, p, change)
		last := state(e).Dest[d.ID].Pages["Child"]
		if last.TitleFixed || last.Summary != "" || len(last.Tags) > 0 || last.Cover != "" || last.Order != 1 || last.Alias != "guide" {
			t.Fatal("explicit clear ignored")
		}
	}
}
func TestReviewScopeExpansion(t *testing.T) {
	for _, follow := range []bool{false, true} {
		e := testEngine(t)
		p := author(e)
		var target string
		expected := 4
		if follow {
			original := publishDocs(t, e, Intent{Target: "new", Root: "Separate", Kind: "tree", Follow: true}, sample("Separate", "原集合成员"))
			target = original.ID
			expected++
		} else {
			target = live(t, e, "wiki", "scope").ID
		}
		root := sample("Root", "父文")
		d := publishDocs(t, e, Intent{Target: target, Root: "Root", Kind: "doc"}, root)
		actor := grantDevice(t, e, d.ID, "view", "preview", "publish", "update", "sync")
		d = change(t, e, d, Request{Action: "sync", Root: "Root", Owner: actor.ID, Mode: "members"})
		prev := d.Scopes["Root"].Epoch
		child := sample("Child", "新章节")
		child.Parent = "Root"
		child.Ancestors = []string{"book", "Root"}
		tree := Intent{Target: d.ID, Root: "Root", Kind: "tree"}
		req := Request{Action: "begin", ID: id(), Intent: tree}
		req.Intent.Sources = []string{"Root", "Child"}
		if _, x := e.publishing(actor, req); x != review {
			t.Fatal("expanded silently")
		}
		if state(e).Dest[d.ID].Scopes["Root"].Kind != "doc" {
			t.Fatal("premature transition")
		}
		tree.Expand = true
		pending := stagePages(t, e, actor, tree, root, child)
		if state(e).Dest[d.ID].Scopes["Root"].Kind != "doc" {
			t.Fatal("preview expanded scope")
		}
		sendAction(t, e, actor, pending)
		d = state(e).Dest[d.ID]
		sc := d.Scopes["Root"]
		if sc.Kind != "tree" || sc.Owner != "" || sc.Mode != "manual" || sc.Epoch != prev+1 || len(sc.Baseline) != 2 || d.Pages["Root"].Version != 1 || d.Pages["Child"].Parent != "Root" {
			t.Fatal("invalid scope baseline")
		}
		d = change(t, e, d, Request{Action: "sync", Mode: "all", Owner: actor.ID, Root: "Root"})
		if d.Scopes["Root"].Mode != "all" {
			t.Fatal("tree not eligible")
		}
		if _, x := e.command(p, Request{Action: "expandScope", Target: d.ID, Root: "Root", ID: id(), Approved: true, Revision: d.Revision}); x == nil {
			t.Fatal("stale expansion")
		}
		clock := nowMS() + 2000
		e.clock = func() int64 { return clock }
		rules := map[string]Observer{}
		for _, class := range []string{"path", "private", "restriction"} {
			rule := Observer{ID: id(), Root: "Root", Device: actor.ID, Class: class}
			rules[class] = rule
			sendAction(t, e, p, Request{Action: "observeRule", Observer: rule})
		}
		var staged []Request
		for _, src := range []string{"Added1", "Added2", "Moved"} {
			for _, class := range []string{"path", "private", "restriction"} {
				r := Request{Action: "challenge", Source: src, Kind: class, Mode: "clear", Sources: []string{"book", "Root"}, Root: rules[class].ID, Epoch: 1, Order: 1, Proof: digest([]string{src, class})}
				if class == "path" {
					if src == "Moved" {
						r.Mode = "moved"
					} else {
						r.Mode = "created"
						r.Target = d.ID
						r.Scope = "Root"
						proof, x := e.reserveCreate(actor, r)
						must(t, x)
						r.Permit = proof["Permit"].(string)
					}
				}
				nonce, x := e.observe(actor, r)
				must(t, x)
				r.Action = "observe"
				r.Challenge = nonce.(M)["Challenge"].(string)
				_, x = e.observe(actor, r)
				must(t, x)
			}
			m := sample(src, "新稿")
			m.Ancestors = []string{"book", "Root"}
			m.Parent = "Root"
			staged = append(staged, stagePages(t, e, actor, Intent{Target: d.ID, Kind: "tree", Root: "Root", Auto: true}, m))
			clock += 1000
		}
		clock += 57500
		sendAction(t, e, actor, staged[0])
		if _, x := e.publishing(actor, staged[1]); x == nil {
			t.Fatal("second page reused first timer")
		}
		clock += 2000
		sendAction(t, e, actor, staged[1])
		if _, x := e.publishing(actor, staged[2]); x == nil {
			t.Fatal("moved page entered automatically")
		}
		actual := state(e).Dest[d.ID]
		if len(actual.Pages) != expected || follow && (actual.Pages["Separate"] == nil || actual.Scopes["Separate"].Kind != "tree") || actual.Pages["Moved"] != nil || actual.Pages["Added1"] == nil || actual.Pages["Added2"] == nil {
			t.Fatal("independent timers invalidated")
		}
		t.Logf("scope converted, two independent timers and moved-in review verified for %s, following=%v", d.Kind, d.Follow)
	}
}
func TestClearByUpdatePermissions(t *testing.T) {
	for _, single := range []bool{true, false} {
		for bits := 0; bits < 8; bits++ {
			e := testEngine(t)
			docs := []Material{sample("A", "甲")}
			keys := []string{"A"}
			if !single {
				docs = append(docs, sample("B", "乙"))
				keys = append(keys, "B")
			}
			d := publishDocs(t, e, Intent{Target: "new", Single: single}, docs...)
			rights := []string{"view", "preview"}
			for j, right := range []string{"update", "remove", "revoke"} {
				if bits&(1<<j) != 0 {
					rights = append(rights, right)
				}
			}
			device := grantDevice(t, e, d.ID, rights...)
			i := Intent{Target: d.ID, Kind: "book", Root: "book", Remove: keys}
			req := Request{Action: "begin", ID: id(), Intent: i}
			if _, x := e.authorize(state(e), device, req, nowMS()); x == nil {
				t.Fatal("cleared before explicit consent")
			}
			req.Intent.Terminate = true
			_, x := e.authorize(state(e), device, req, nowMS())
			if (x == nil) != (bits == 7) {
				t.Fatalf("wrong update clear permission matrix %d", bits)
			}
			status(t, e, d.URL, 200, "合成A", "")
			if bits != 7 {
				continue
			}
			cancel := stagePages(t, e, device, req.Intent)
			sendAction(t, e, device, Request{Action: "cancel", ID: cancel.ID})
			status(t, e, d.URL, 200, "合成A", "")
			ready := stagePages(t, e, device, req.Intent)
			if !single {
				d = change(t, e, d, Request{Action: "remove", Sources: []string{"A"}})
				if _, x = e.publishing(device, ready); x != conflict {
					t.Fatal("stale clear accepted")
				}
				status(t, e, d.URL, 200, "合成B", "合成A")
				req.Intent.Remove = []string{"B"}
				ready = stagePages(t, e, device, req.Intent)
			}
			sendAction(t, e, device, ready)
			status(t, e, d.URL, 404, "", "甲")
			if state(e).Dest[d.ID].Status != "revoked" {
				t.Fatal("empty collection was not revoked")
			}
		}
	}
}
func TestSegmentedNavigationSixLevels(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "manual", "nav")
	docs := make([]Material, 501)
	for n := range docs {
		docs[n] = sample(fmt.Sprintf("Doc%03d", n+1), "公开内容")
		docs[n].Order = n
		if n > 495 {
			docs[n].Parent = docs[n-1].Source
			docs[n].Ancestors = append(slices.Clone(docs[n-1].Ancestors), docs[n-1].Source)
		}
	}
	d = publishDocs(t, e, Intent{Target: d.ID}, docs...)
	snapshot := state(e)
	begin := time.Now()
	direct := copyState(snapshot)
	typedTime := time.Since(begin)
	begin = time.Now()
	comparison := clone(snapshot)
	referenceTime := time.Since(begin)
	if !bytes.Equal(encode(direct), encode(comparison)) {
		t.Fatal("state copy changed the committed representation")
	}
	t.Logf("single 501-page state copy: direct %v, JSON comparison %v; no throughput claim", typedTime, referenceTime)
	first := d.URL
	status(t, e, first, 200, "下一段", "合成Doc501")
	status(t, e, first+"?directory=6", 200, "合成Doc501", "合成Doc495")
	last := d.pageURL(d.Pages["Doc501"])
	_, body := visit(e, last)
	for i := range 6 {
		if !strings.Contains(body, fmt.Sprintf("class=\"level%d\"", i)) || !strings.Contains(body, fmt.Sprintf("合成Doc%03d", 496+i)) {
			t.Fatal("ancestor or level missing", i)
		}
	}
	if !strings.Contains(body, "上一段") || !strings.Contains(body, "501–501 / 501") || !strings.Contains(body, "aria-current=\"page\"") {
		t.Fatal("cannot navigate to current chapter")
	}
}
func TestGenerationCopiesAndAuthorPriority(t *testing.T) {
	e := testEngine(t)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("A", "正文"))
	actor := grantDevice(t, e, d.ID, "view", "preview")
	s := state(e)
	before := encode(s)
	next := copyState(s)
	if !reflect.DeepEqual(next, s) {
		t.Fatal("copy altered data")
	}
	next.Dest[d.ID].Pages["A"].Ancestors[0] = "other"
	next.Dest[d.ID].Pages["A"].Roots[0] = "different"
	next.Devices[actor.ID].Grants[d.ID].Rights[0] = "changed"
	next.Events[0].Action = "other"
	next.Dest[d.ID].First["A"] = 133
	for _, o := range next.Ops {
		if len(o.Intent.Sources) > 0 {
			o.Intent.Sources[0] = "B"
		}
	}
	if !bytes.Equal(before, encode(s)) {
		t.Fatal("published state mutated")
	}
	done, x := e.auth.admitPassword(true)
	must(t, x)
	response := make(chan bool, 1)
	go func() {
		release, x := e.auth.admitPassword(false)
		if x == nil {
			release()
		}
		response <- x == nil
	}()
	select {
	case <-response:
		t.Fatal("reader bypassed active owner")
	case <-time.After(20 * time.Millisecond):
	}
	done()
	if !<-response {
		t.Fatal("reader was not resumed")
	}
}

func TestThreeIndependentSiteAndArticleSwitches(t *testing.T) {
	combinations := 0
	for mask := 0; mask < 8; mask++ {
		e := testEngine(t)
		upper := func(bit int) string {
			if mask&(1<<bit) != 0 {
				return "on"
			}
			return "off"
		}
		policy := Policy{Discover: upper(0), Index: upper(1), Feed: upper(2)}
		d := live(t, e, "blog", "blog")
		m := sample("A", "唯一关键词青禾 [[file:0]]")
		m.Title = "可发现甲"
		m.Summary = "甲文摘要"
		m.Tags = []string{"甲标签"}
		m.Cover = "0"
		cmd, _ := uploadReview(t, e, author(e), Intent{Target: d.ID, Root: "book", Kind: "book"}, m, 55)
		sendAction(t, e, author(e), cmd)
		other := sample("Other", "参见 [[ref:0]]")
		other.Refs = []Reference{{Source: "A"}}
		extra := sample("Back", "另一处同站引用 [[ref:0]]")
		extra.Refs = []Reference{{Source: "A"}}
		d = publishDocs(t, e, Intent{Target: d.ID}, other, extra)
		d = change(t, e, d, Request{Action: "article", Source: "Other", Alias: "other", Policy: Policy{Index: "off"}, Approved: true})
		d = change(t, e, d, Request{Action: "editSite", Name: d.Name, URL: d.URL, Policy: policy})
		deep := d.pageURL(d.Pages["A"])
		thumb := filePath(d, d.Pages["A"].Assets[0], "thumb")
		file := filePath(d, d.Pages["A"].Assets[0], "download")
		fields := []string{"", "off", "on"}
		for _, v := range fields {
			for _, i := range fields {
				for _, f := range fields {
					d = change(t, e, d, Request{Action: "article", Source: "A", Alias: "a", Approved: true, Policy: Policy{v, i, f}})
					visible := policy.Discover == "on" && v != "off"
					indexed := visible && i != "off" && policy.Index == "on"
					feed := visible && f != "off" && policy.Feed == "on"
					expect := func(exit, body, marker string, yes bool) {
						t.Helper()
						if strings.Contains(body, marker) != yes {
							t.Fatalf("%s upper=%03b article=%q,%q,%q expected=%v", exit, mask, v, i, f, yes)
						}
					}
					_, home := visit(e, d.URL)
					_, result := visit(e, d.URL+"search?q=青禾")
					_, tags := visit(e, d.URL+"search?tag=甲标签")
					_, otherBody := visit(e, d.pageURL(d.Pages["Other"]))
					_, mapBody := visit(e, d.URL+"sitemap")
					_, rss := visit(e, d.URL+"feed")
					expect("home", home, "可发现甲", visible)
					expect("suggestion", home, "<option value=\"可发现甲\"", visible)
					expect("thumbnail", home, thumb, visible)
					expect("tag", tags, "甲文摘要", visible)
					expect("search", result, "1 篇结果", visible)
					expect("search cover", result, thumb, visible)
					expect("neighbor or reference", otherBody, deep, visible)
					expect("reference placeholder", otherBody, "未公开引用", !visible)
					expect("map", mapBody, deep, indexed)
					expect("feed link", rss, deep, feed)
					expect("feed summary", rss, "甲文摘要", feed)
					w := httptest.NewRecorder()
					e.ServeHTTP(w, httptest.NewRequest("GET", deep, nil))
					if w.Code != 200 {
						t.Fatal("controlled direct visit unavailable")
					}
					expect("text", w.Body.String(), "唯一关键词青禾", true)
					expect("external card", w.Body.String(), "og:title", indexed)
					expect("external description", w.Body.String(), "og:description", indexed)
					expect("external image", w.Body.String(), "og:image", indexed)
					expect("robots", w.Header().Get("X-Robots-Tag"), "index, follow", indexed)
					expect("backlink", w.Body.String(), "引用此页", visible)
					status(t, e, file, 200, "", "")
					status(t, e, thumb, 200, "", "")
					combinations++
				}
			}
		}
		d = change(t, e, d, Request{Action: "article", Source: "A", Alias: "a", Approved: true, Policy: Policy{"off", "off", "off"}})
		d = change(t, e, d, Request{Action: "editSite", Name: d.Name, URL: d.URL, Policy: Policy{"off", "off", "off"}})
		d = change(t, e, d, Request{Action: "editSite", Name: d.Name, URL: d.URL, Policy: Policy{"on", "on", "on"}})
		status(t, e, d.URL, 200, "合成Other", "可发现甲")
		change(t, e, d, Request{Action: "stop"})
		for _, u := range []string{deep, thumb, file, d.URL, d.URL + "search?q=青禾", d.URL + "sitemap", d.URL + "feed"} {
			status(t, e, u, 404, "", "可发现甲")
		}
	}
	t.Log("8 independent upper combinations x 27 per-article combinations", combinations)
}

func TestFocusedApprovalsAppendWithinEachDestination(t *testing.T) {
	e := testEngine(t)
	for _, scenario := range []struct {
		kind string
		last int
	}{{"wiki", 7}, {"manual", 18}, {"share", 30}} {
		target := "new"
		if scenario.kind != "share" {
			target = live(t, e, scenario.kind, "append-"+scenario.kind).ID
		}
		makeChild := func(src string) Material {
			page := sample(src, "正文"+src)
			page.Ancestors = []string{"book", "Root"}
			page.Order = 1 // every focused scan contains only root and this child
			page.Edits = []string{}
			return page
		}
		root, prior := sample("Root", "根"), makeChild("Existing")
		prior.Parent = "Root"
		prior.Order = scenario.last
		prior.Edits = []string{"order"}
		d := publishDocs(t, e, Intent{Target: target, Kind: "tree", Root: "Root", Follow: scenario.kind == "share"}, root, prior)
		actor := grantDevice(t, e, d.ID, "view", "preview", "publish", "update")
		i := Intent{Target: d.ID, Kind: "tree", Root: "Root"}
		first := stagePages(t, e, actor, i, makeChild("ZFirst"))
		stale := stagePages(t, e, actor, i, makeChild("ASecond"))
		sendAction(t, e, actor, first)
		if _, x := e.publishing(actor, stale); x != conflict {
			t.Fatalf("stale sibling preview accepted: %v", x)
		}
		second := stagePages(t, e, actor, i, makeChild("ASecond"))
		proposed := sendAction(t, e, actor, Request{Action: "query", ID: second.ID})["Pages"].([]M)[0]
		if proposed["Order"] != scenario.last+2 || proposed["Parent"] != "Root" {
			t.Fatal("preview lost appended order or ancestry")
		}
		sendAction(t, e, actor, second)
		d = state(e).Dest[d.ID]
		for n, key := range []string{"Existing", "ZFirst", "ASecond"} {
			row := d.Pages[key]
			if row.Parent != "Root" || row.Order != scenario.last+n || row.Version != 1 {
				t.Fatal("unexpected order, parent or version", key, row.Order)
			}
		}
		ordered := publicList(d)
		for n, key := range []string{"Root", "Existing", "ZFirst", "ASecond"} {
			if ordered[n].Source != key {
				t.Fatal("unstable sibling order")
			}
		}
		_, html := visit(e, d.pageURL(d.Pages["ZFirst"]))
		for _, linkText := range []string{"上一篇　" + link(d, d.Pages["Existing"]), "下一篇　" + link(d, d.Pages["ASecond"])} {
			if !strings.Contains(html, linkText) {
				t.Fatal("wrong neighbor in " + scenario.kind)
			}
		}
		unchanged := stagePages(t, e, actor, i, makeChild("ZFirst"))
		if sendAction(t, e, actor, unchanged)["State"] != "unchanged" {
			t.Fatal("rechecking existing sibling reordered it")
		}
		check := clone(d)
		check.Pages["ZFirst"].Order = check.Pages["ASecond"].Order
		initial := publicList(check)
		check.Pages["ASecond"].Access, check.Pages["ZFirst"].Access = check.Pages["ZFirst"].Access, check.Pages["ASecond"].Access
		again := publicList(check)
		for n := range initial {
			if initial[n].Source != again[n].Source {
				t.Fatal("tie broken by random access identity")
			}
		}
		t.Logf("%s: existing order %d, appended %d then %d; both neighbors, old version and concurrent preview conflict checked", scenario.kind, scenario.last, scenario.last+1, scenario.last+2)
	}
}
func TestMemberSubmissionBoundary(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	keys := make([]string, 2001)
	for j := range keys {
		keys[j] = fmt.Sprintf("Doc%d", j)
	}
	cmd := Request{Action: "begin", ID: id(), Intent: Intent{Target: "new", Root: "book", Kind: "book", Sources: keys[:2000]}}
	if out := sendAction(t, e, p, cmd); out["State"] != "ready" {
		t.Fatal("2000 rejected")
	}
	sendAction(t, e, p, Request{Action: "cancel", ID: cmd.ID})
	cmd.ID = id()
	cmd.Intent.Sources = keys
	if _, x := e.publishing(p, cmd); x != invalid {
		t.Fatalf("2001 accepted %v", x)
	}
	if state(e).Ops[key(p.ID, cmd.ID)] != nil {
		t.Fatal("over-limit request registered")
	}
	t.Log("2000 accepted at begin then cancelled; 2001 rejected before upload or operation creation")
}
func TestSelectionProjectionBeforeExpansion(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "manual", "selections")
	page := sample("Guide", "说明\n\n[[table:0]]\n\n〔公式 · 平方〕")
	table := FrozenTable{Columns: []string{"色"}, Rows: [][]string{{"赤霞"}}, Evidence: sum([]byte("approved cell"))}
	page.Tables = []FrozenTable{table}
	page.Selections = []DynamicSelection{
		{Key: sum([]byte("view")), Kind: "table", Cells: []string{sum([]byte("row/field"))}, Evidence: table.Evidence},
		{Key: sum([]byte("formula")), Kind: "formula", Alternative: "平方"},
	}
	d = publishDocs(t, e, Intent{Target: d.ID}, page)
	p := grantDevice(t, e, d.ID, "view", "preview", "update")
	view, now, err := e.read()
	must(t, err)
	row := e.snapshot(p, view, now)["Dest"].([]M)[0]["Pages"].([]M)[0]
	if row["BodyMark"] != sum([]byte(page.Markdown)) || row["BodyMark"] == d.Pages["Guide"].Body || len(row["Selections"].([]DynamicSelection)) != 2 {
		t.Fatal("source compared to expanded output or missing retained choices")
	}
	body, _ := e.object(d.Pages["Guide"].Body)
	if !strings.Contains(string(body), "赤霞") || strings.Contains(string(body), "[[table:") {
		t.Fatal("reader table did not expand")
	}
	for range 2 {
		cmd := stagePages(t, e, p, Intent{Target: d.ID}, page)
		if sendAction(t, e, p, cmd)["State"] != "unchanged" {
			t.Fatal("same approved content created new version")
		}
	}
	prior := state(e).Dest[d.ID].Pages["Guide"]
	next := copyDoc(prior.Doc)
	next.Selections = nil
	if guardSelectionEdit(prior, Material{}, &next) == nil {
		t.Fatal("lost selections accepted without explicit edit")
	}
	if guardSelectionEdit(prior, Material{Edits: []string{"dynamic"}}, &next) != nil {
		t.Fatal("explicit edit blocked")
	}
	extracted := copyState(state(e))
	extracted.Dest[d.ID].Pages["Guide"].Selections[0].Cells[0] = "edited"
	if prior.Selections[0].Cells[0] == "edited" {
		t.Fatal("mutable selection leaked across a generation")
	}
	readOnly := grantDevice(t, e, d.ID, "view")
	view, now, err = e.read()
	must(t, err)
	partial := e.snapshot(readOnly, view, now)["Dest"].([]M)[0]["Pages"].([]M)[0]
	if partial["Selections"] != nil || partial["BodyMark"] != nil {
		t.Fatal("selection metadata exposed to a view-only device")
	}
	t.Log("approved cells and formula rechecked twice against pre-expansion Markdown, no version churn, view-only metadata withheld")
}

func TestBatchReservesExplicitSiblingPositions(t *testing.T) {
	for _, kind := range []string{"wiki", "manual", "share"} {
		for _, reverse := range []bool{false, true} {
			name := kind + "/explicit-first"
			if reverse {
				name = kind + "/default-first"
			}
			t.Run(name, func(t *testing.T) {
				e := testEngine(t)
				target := "new"
				if kind != "share" {
					target = live(t, e, kind, "mixed-batch").ID
				}
				child := func(id string, order int, explicit bool) Material {
					v := sample(id, "章节正文 "+id)
					v.Parent = "Root"
					v.Ancestors = []string{"book", "Root"}
					v.Order = order
					v.Edits = []string{}
					if explicit {
						v.Edits = append(v.Edits, "order")
					}
					return v
				}
				d := publishDocs(t, e, Intent{Target: target, Root: "Root", Kind: "tree", Follow: kind == "share"}, sample("Root", "根"), child("Original", 7, true))
				old := d.Pages["Original"]
				oldURL := d.pageURL(old)
				actor := grantDevice(t, e, d.ID, "view", "preview", "publish", "update")
				scope := Intent{Target: d.ID, Kind: "tree", Root: "Root"}
				specified, implicit := child("Specified", 8, true), child("Default", 1, false)
				docs := []Material{specified, implicit}
				if reverse {
					slices.Reverse(docs)
				}
				stale := stagePages(t, e, actor, scope, child("Concurrent", 1, false))
				cmd := stagePages(t, e, actor, scope, docs...)
				rows := sendAction(t, e, actor, Request{Action: "query", ID: cmd.ID})["Pages"].([]M)
				want := map[string]int{"Original": 7, "Specified": 8, "Default": 9}
				for _, r := range rows {
					if want[r["Source"].(string)] != r["Order"] {
						t.Fatal("incorrect candidate position", r["Source"], r["Order"])
					}
				}
				sendAction(t, e, actor, cmd)
				if _, x := e.publishing(actor, stale); x != conflict {
					t.Fatal("concurrent preview not rejected", x)
				}
				d = state(e).Dest[d.ID]
				if d.pageURL(d.Pages["Original"]) != oldURL || d.Pages["Original"].Version != old.Version {
					t.Fatal("existing sibling changed")
				}
				for src, pos := range want {
					p := d.Pages[src]
					if p.Order != pos || p.Parent != "Root" {
						t.Fatalf("%s order %d parent %s", src, p.Order, p.Parent)
					}
				}
				_, body := visit(e, d.pageURL(d.Pages["Specified"]))
				if !strings.Contains(body, "上一篇　"+link(d, d.Pages["Original"])) || !strings.Contains(body, "下一篇　"+link(d, d.Pages["Default"])) {
					t.Fatal("wrong previous or next link")
				}
				unchanged := stagePages(t, e, actor, scope, docs...)
				if sendAction(t, e, actor, unchanged)["State"] != "unchanged" {
					t.Fatal("repeat insertion changed a member")
				}
				t.Log("tail 8, explicit 9, default 10; preview, commit, old URL, neighbors, stale preview and unchanged retry checked")
			})
		}
	}
}
