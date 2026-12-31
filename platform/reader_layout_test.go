package main

import (
	"net/url"
	"strings"
	"testing"
)

func TestReaderSingleShareSurface(t *testing.T) {
	e := testEngine(t)
	m := sample("PrivateSource", "# 岸边\n\n独立正文标记")
	m.Title = "独立标题标记"
	m.Tags = []string{"目录外的标签"}
	d := publishDocs(t, e, Intent{Target: "new", Single: true}, m)
	code, body := visit(e, d.URL)
	if code != 200 || !strings.Contains(body, m.Title) || !strings.Contains(body, `data-link="`+esc(d.URL)+`"`) {
		t.Fatal("single page lost article or canonical share link")
	}
	for _, marker := range []string{"<aside", "<footer", "/admin/", "/p/", "role=\"search\"", "目录外的标签", "PrivateSource"} {
		if strings.Contains(body, marker) {
			t.Fatal("unrelated navigation or source exposed", marker)
		}
	}
	protected := publishDocs(t, e, Intent{Target: "new", Single: true, Password: id()}, m)
	for _, address := range []string{protected.URL, protected.pageURL(protected.Pages[m.Source]), protected.URL + "search?q=独立正文标记"} {
		code, gate := visit(e, address)
		if code != 401 || !strings.Contains(gate, `aria-describedby="gate-msg"`) || !strings.Contains(gate, `id="reveal" type="button"`) || strings.Contains(gate, m.Title) || strings.Contains(gate, "独立正文标记") || strings.Contains(gate, "/p/") {
			t.Fatal("gate leaked article data or lost accessible controls")
		}
	}
}

func TestReaderArchiveAndSearchSurface(t *testing.T) {
	e := testEngine(t)
	d := live(t, e, "blog", "pages")
	a, b, c := sample("One", "第一篇"), sample("Two", "不可列出"), sample("Three", "第三篇")
	a.Order, b.Order, c.Order = 1, 2, 3
	d = publishDocs(t, e, Intent{Target: d.ID}, a, b, c)
	d = change(t, e, d, Request{Action: "article", Source: b.Source, Alias: b.Alias, Approved: true, Policy: Policy{Discover: "off"}})
	_, body := visit(e, d.pageURL(d.Pages[a.Source]))
	if !strings.Contains(body, `class="archive" href="`+esc(d.URL)+`"`) || !strings.Contains(body, "下一篇　"+link(d, d.Pages[c.Source])) || strings.Contains(body, b.Title) {
		t.Fatal("blog navigation must use only discoverable pages")
	}
	d = change(t, e, d, Request{Action: "editSite", Name: d.Name, URL: d.URL, Home: a.Source, Policy: d.Policy})
	status(t, e, d.URL, 200, `class="archive" href="`+esc(d.URL)+`search"`, b.Title)
	status(t, e, d.URL+"search", 200, c.Title, b.Title)
	tag := `"><img src=x>`
	status(t, e, d.URL+"search?tag="+url.QueryEscape(tag), 200, esc(tag), tag)
	d = change(t, e, d, Request{Action: "editSite", Name: d.Name, URL: d.URL, Policy: Policy{Discover: "off"}})
	status(t, e, d.pageURL(d.Pages[a.Source]), 200, a.Title, "全部文章")
}
