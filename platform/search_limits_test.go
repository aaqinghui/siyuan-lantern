package main

import (
	"context"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestSearchLimitFeedbackAndScope(t *testing.T) {
	e := testEngine(t)
	site := live(t, e, "manual", "guide")
	site = publishDocs(t, e, Intent{Target: site.ID}, sample("Public", "不要带入错误页的标记"))
	secure := publishDocs(t, e, Intent{Target: "new", Password: id()}, sample("Protected", "需验证后查找"))
	query := site.URL + "search?q=手册"
	for range cap(e.searches) {
		e.searches <- struct{}{}
	}
	status(t, e, query, 429, "重新查找", "不要带入错误页的标记")
	status(t, e, secure.URL+"search?q=词", 401, "验证访问密码", "需验证后查找")
	status(t, e, site.pageURL(site.Pages["Public"]), 200, "不要带入错误页的标记", "")
	for range cap(e.searches) {
		<-e.searches
	}
	status(t, e, site.URL+"search?q="+strings.Repeat("文", 81), 422, "80 个字符", "不要带入错误页的标记")
	status(t, e, site.URL+"search?q="+strings.Repeat("word+", 11), 422, "10 个关键词", "")
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	req := httptest.NewRequest("GET", query, nil).WithContext(ctx)
	w := httptest.NewRecorder()
	e.ServeHTTP(w, req)
	if w.Code != 429 || w.Header().Get("Retry-After") != "3" || strings.Contains(w.Body.String(), "篇结果") || len(e.searches) != 0 {
		t.Fatal("cancelled search claimed results or leaked a slot")
	}
	status(t, e, site.URL+"search?q=标记", 200, "1 篇结果", "")
}

func TestPlainSearchMatchesSanitizedParagraph(t *testing.T) {
	e := testEngine(t)
	d := newDest("wiki")
	for _, text := range []string{"普通正文 2026。", "MixEd ABC 01", "彩色 🌿", "Ｋｅｙｗｏｒｄ ①", "Ñ 例 ひらがな", "甲、乙"} {
		got, ok := plainParagraph([]byte(text))
		if !ok || len(got.Outline) != 0 {
			t.Fatal("plain paragraph not recognized")
		}
		r := e.renderApproved([]byte(text), d, &Page{}, false, false)
		if got.Text != strings.TrimSpace(normalized(r.Text)) {
			t.Fatal("normalization differs from reader")
		}
	}
	for _, text := range []string{"# section", "**hidden**", "表格 | 列", "[text](https://example.invalid)", "\n", " a", "甲\n乙", "\x00", "[[file:0]]", "{attribute}", "a &amp; b", "<hidden>", "- item", "1. item", "~~暗文~~", "\x60code\x60"} {
		if _, ok := plainParagraph([]byte(text)); ok {
			t.Fatal("Markdown bypass")
		}
	}
}

func TestMissingSearchBodyIsNotAnEmptyResult(t *testing.T) {
	e := testEngine(t)
	d := publishDocs(t, e, Intent{Target: "new"}, sample("Guide", "独立条件"))
	file := filepath.Join(e.Data, "objects", d.Pages["Guide"].Body)
	must(t, os.Rename(file, file+".missing"))
	status(t, e, d.URL+"search?q=条件", 503, "暂时无法核实", "0 篇结果")
	must(t, os.Rename(file+".missing", file))
	status(t, e, d.URL+"search?q=条件", 200, "1 篇结果", "")
}

func TestChapterBodySearchAndEmptyBranches(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "manual", "book")
	root := sample("Root", "")
	a := sample("Page", "全角 ＡＢＣ\n\n## 预备条件\n\n一段话\n\n## 具体操作\n\n登记编号 Ａ１，使用青禾。\n\n## 验证结果\n\n检查青禾。")
	a.Parent = "Root"
	a.Ancestors = []string{"book", "Root"}
	empty := sample("Empty", "")
	empty.Parent = "Root"
	empty.Ancestors = []string{"book", "Root"}
	d = publishDocs(t, e, Intent{Target: d.ID}, root, a, empty)
	url := d.URL + "search?q=青禾"
	code, page := visit(e, url)
	if code != 200 || !strings.Contains(page, "1 篇结果") || strings.Count(page, "class=\"section-hit\"") != 2 || strings.Contains(page, "预备条件") || !strings.Contains(page, "具体操作") || !strings.Contains(page, "验证结果") {
		t.Fatal("did not return only matching section anchors")
	}
	before := e.searchData(d, d.Pages["Page"])
	e.corpus.Clear()
	after := e.searchData(d, d.Pages["Page"])
	if len(after.matches([]string{"a1"})) != 1 || after.matches([]string{"a1"})[0].ID != before.Outline[1].ID {
		t.Fatal("normalization shifted a section")
	}
	status(t, e, d.pageURL(d.Pages["Page"]), 200, "id=\""+before.Outline[1].ID+"\"", "")
	change(t, e, d, Request{Action: "remove", Sources: []string{"Page"}})
	status(t, e, d.URL, 200, "暂无公开内容", "合成Root")
	status(t, e, url, 200, "0 篇结果", "具体操作")
}
