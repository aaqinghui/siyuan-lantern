package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"mime"
	"net/http"
	"net/url"
	"os"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

func neutral(w http.ResponseWriter, code int) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("X-Robots-Tag", "noindex, nofollow")
	w.WriteHeader(code)
	io.WriteString(w, shell("暂不可用", "", `<main class="gate"><strong class="brand"><b aria-hidden="true">灯</b>灯台</strong><h1>暂时无法打开</h1><p>请核对地址，或向分享者确认访问条件。</p><form method="get"><button id="retry">重新检查</button></form></main>`, "pine"))
}
func shell(title, head, content, color string) string {
	return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>` + esc(title) + `</title><link rel="stylesheet" href="/static/reader.css"><script defer src="/static/reader.js"></script>` + head + `</head><body class="` + esc(color) + `">` + content + `</body></html>`
}
func (e *Engine) send(w http.ResponseWriter, r *http.Request, v View, until int64, code int, b []byte) {
	if !e.allow(v, until) {
		for k := range w.Header() {
			if !strings.HasPrefix(k, "X-") && !strings.HasPrefix(k, "Cache-") && k != "Content-Security-Policy" {
				w.Header().Del(k)
			}
		}
		if v.Reader != "" && !v.Retried && (r.Method == "GET" || r.Method == "HEAD") {
			if fresh, n, x := e.read(); x == nil {
				fresh.Retried = true
				w.Header().Set("X-Robots-Tag", "noindex, nofollow")
				w.Header().Set("Referrer-Policy", "no-referrer")
				e.visitor(w, r, fresh, n, v.RequestRoot)
				return
			}
		}
		neutral(w, 404)
		return
	}
	w.Header().Set("Content-Length", strconv.Itoa(len(b)))
	w.WriteHeader(code)
	if r.Method == "HEAD" {
		return
	}
	for len(b) > 0 {
		n := min(len(b), 32768)
		if !e.allow(v, until) {
			return
		}
		if _, x := w.Write(b[:n]); x != nil {
			return
		}
		b = b[n:]
	}
}
func (e *Engine) gatePage(w http.ResponseWriter, r *http.Request, v View, d *Destination, n int64) {
	w.Header().Set("Referrer-Policy", "same-origin")
	msg := "请向分享者获取访问密码。"
	if r.Method == "POST" {
		if r.Header.Get("Origin") != strings.TrimSuffix(v.S.Settings.Base, "/") || !e.auth.limit(r, "reader/"+d.ID, 15) {
			msg = "请稍后再试。"
		} else {
			r.Body = http.MaxBytesReader(w, r.Body, 4096)
			if _, x := e.auth.password(r.PostFormValue("password"), d.Password, false); x == nil {
				if !e.allow(v, d.Deadline) {
					neutral(w, 404)
					return
				}
				e.auth.issue(w, v.S, d.ID, d.Session, n)
				w.Header().Set("Location", r.URL.Path)
				w.WriteHeader(303)
				return
			} else if x == limited {
				msg = "验证繁忙，请稍后再试。"
			} else {
				msg = "密码未通过，请重新输入。"
			}
		}
	}
	content := `<main class="gate"><strong class="brand"><b aria-hidden="true">灯</b>灯台 · 独立分享</strong><h1>验证访问密码</h1><form method="post"><label for="password">访问密码</label><div class="secret"><input id="password" type="password" autofocus required aria-describedby="gate-msg" name="password" autocomplete="current-password"><button id="reveal" type="button" aria-controls="password" hidden>显示</button></div><p id="gate-msg" role="status">` + esc(msg) + `</p><button>继续阅读</button></form></main>`
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	e.send(w, r, v, d.Deadline, 401, []byte(shell("验证访问", "", content, "pine")))
}
func (e *Engine) serveAsset(w http.ResponseWriter, r *http.Request, v View, d *Destination, parts []string, until int64) {
	if len(parts) != 3 {
		neutral(w, 404)
		return
	}
	for _, p := range d.Pages {
		if !p.Approved || p.Hold != "" {
			continue
		}
		for _, a := range p.Assets {
			purpose, k := parts[1], parts[2]
			if k == "" || !(purpose == "view" && k == a.View || purpose == "download" && k == a.Download || purpose == "thumb" && k == a.Thumb) {
				continue
			}
			h := a.Hash
			if purpose == "thumb" {
				h = a.Small
			}
			v.AssetSource = p.Source
			stream, x := e.verifyAsset(r, v, until, h)
			if x != nil {
				neutral(w, 404)
				return
			}
			defer stream.file.Close()
			first, last, code := assetRange(r.Header.Get("Range"), stream.size)
			if code == 416 {
				neutral(w, 416)
				return
			}
			if !e.allow(v, until) {
				neutral(w, 404)
				return
			}
			if code == 206 {
				w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", first, last, stream.size))
			}
			w.Header().Set("Accept-Ranges", "bytes")
			w.Header().Set("Content-Type", a.Type)
			if purpose == "download" || a.Type == "application/pdf" || strings.HasPrefix(a.Type, "text/") {
				w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": a.Name}))
			}
			w.Header().Set("Content-Length", strconv.Itoa(last-first+1))
			w.WriteHeader(code)
			if r.Method != "HEAD" {
				e.sendVerifiedAsset(w, r, v, until, stream, first, last)
			}
			return
		}
	}
	neutral(w, 404)
}

// Pin one regular file. Validate the full digest before exposing even HEAD or
// Range, then authenticate each bounded block again just before writing it.
// A 64 MiB object needs at most 64 KiB of block hashes and one 32 KiB buffer.

type verifiedAsset struct {
	file   *os.File
	size   int
	blocks [][sha256.Size]byte
}

func (e *Engine) verifyAsset(r *http.Request, v View, until int64, hash string) (*verifiedAsset, error) {
	f, size, err := e.openObject(hash)
	if err != nil {
		return nil, err
	}
	if size < 1 {
		f.Close()
		return nil, invalid
	}
	blocks := make([][sha256.Size]byte, (size+assetSegment-1)/assetSegment)
	var buf [assetSegment]byte
	mayRead := func() bool { return r.Context().Err() == nil && e.allow(v, until) }
	if err = scanObject(f, size, hash, buf[:], mayRead, blocks); err != nil {
		f.Close()
		return nil, err
	}
	return &verifiedAsset{f, size, blocks}, nil
}

func assetRange(value string, size int) (int, int, int) {
	if value == "" {
		return 0, size - 1, 200
	}
	start, end, found := strings.Cut(strings.TrimPrefix(value, "bytes="), "-")
	if !found || !strings.HasPrefix(value, "bytes=") || start == "" && end == "" {
		return 0, 0, 416
	}
	parse := func(s string) (int, error) {
		n, err := strconv.ParseUint(s, 10, 63)
		return int(n), err
	}
	first, last := 0, size-1
	var err error
	if start == "" {
		count, x := parse(end)
		if x != nil || count == 0 {
			return 0, 0, 416
		}
		first = max(0, size-count)
	} else {
		first, err = parse(start)
		if err == nil && end != "" {
			last, err = parse(end)
		}
	}
	if err != nil || first < 0 || last < first || first >= size {
		return 0, 0, 416
	}
	return first, min(last, size-1), 206
}
func (e *Engine) sendVerifiedAsset(w http.ResponseWriter, r *http.Request, v View, until int64, s *verifiedAsset, first, last int) {
	var buf [assetSegment]byte
	for i := first / assetSegment; i <= last/assetSegment; i++ {
		if r.Context().Err() != nil || !e.allow(v, until) {
			return
		}
		offset := i * assetSegment
		chunk := buf[:min(assetSegment, s.size-offset)]
		if _, x := s.file.ReadAt(chunk, int64(offset)); x != nil || sha256.Sum256(chunk) != s.blocks[i] {
			return
		}
		part := chunk[max(0, first-offset):min(len(chunk), last-offset+1)]
		if r.Context().Err() != nil || !e.allow(v, until) {
			return
		}
		if n, x := w.Write(part); x != nil || n != len(part) {
			return
		}
	}
}

func project(v View, d *Destination, onlyIndex bool) *Destination {
	x := *d
	x.Pages = map[string]*Page{}
	for k, p := range d.Pages {
		if p.Approved && p.Hold == "" && !v.blocked(d, p) && (!onlyIndex || p.Policy.index(d.Policy)) {
			x.Pages[k] = p
		}
	}
	for {
		changed := false
		for src, p := range x.Pages {
			for _, ref := range p.Refs {
				if ref.Required && !refOK(&x, ref) {
					delete(x.Pages, src)
					changed = true
					break
				}
			}
		}
		if !changed {
			break
		}
	}
	return &x
}
func resolve(s *State, root, path string) (*Destination, string, bool) {
	for _, d := range s.Dest {
		for _, address := range append(slices.Clone(d.Redirects), d.URL) {
			if rootOf(address) != root {
				continue
			}
			u, _ := url.Parse(address)
			prefix := u.Path
			if path == strings.TrimSuffix(prefix, "/") {
				return d, "", address != d.URL
			}
			if !strings.HasPrefix(path, prefix) {
				continue
			}
			rest := strings.Trim(strings.TrimPrefix(path, prefix), "/")
			if prefix == "/" && rest != "" && !slices.Contains([]string{"p", "file", "search", "feed", "sitemap"}, strings.Split(rest, "/")[0]) {
				continue
			}
			return d, rest, address != d.URL
		}
	}
	return nil, "", false
}
func (e *Engine) visitor(w http.ResponseWriter, r *http.Request, v View, n int64, root string) {
	d, rest, moved := resolve(v.S, root, r.URL.Path)
	if d == nil || !d.active(n) || v.blocked(d, nil) {
		neutral(w, 404)
		return
	}
	v.Reader = d.ID
	v.RequestRoot = root
	if d.share() && r.URL.Path == strings.TrimSuffix(strings.TrimPrefix(d.URL, root[:len(root)-1]), "/") {
		w.Header().Set("Location", d.URL)
		e.send(w, r, v, d.Deadline, 303, nil)
		return
	}
	until := d.Deadline
	if d.Password != "" {
		session := e.auth.cookie(r, v.S, d.ID, d.Session, n)
		if session == 0 {
			e.gatePage(w, r, v, d, n)
			return
		}
		until = minDeadline(until, session)
	}
	if r.Method != "GET" && r.Method != "HEAD" {
		neutral(w, 405)
		return
	}
	d = project(v, d, false)
	parts := strings.Split(rest, "/")
	if len(d.Pages) == 0 && d.share() {
		neutral(w, 404)
		return
	}
	var page *Page
	if parts[0] == "p" && len(parts) == 3 {
		for _, p := range d.Pages {
			if p.Access == parts[2] && (p.Alias == parts[1] || slices.Contains(p.Old, parts[1])) {
				page = p
				break
			}
		}
		if page == nil {
			neutral(w, 404)
			return
		}
		if moved || page.Alias != parts[1] {
			w.Header().Set("Location", d.pageURL(page))
			e.send(w, r, v, until, 302, nil)
			return
		}
	} else if moved {
		if rest != "" {
			neutral(w, 404)
			return
		}
		w.Header().Set("Location", d.URL)
		e.send(w, r, v, until, 302, nil)
		return
	} else if parts[0] == "file" {
		e.serveAsset(w, r, v, d, parts, until)
		return
	} else if rest == "feed" || rest == "sitemap" {
		if d.share() || d.Policy.Discover != "on" || rest == "feed" && (d.Kind != "blog" || d.Policy.Feed != "on") || rest == "sitemap" && d.Policy.Index != "on" {
			neutral(w, 404)
			return
		}
		w.Header().Set("Content-Type", "application/xml; charset=utf-8")
		e.send(w, r, v, until, 200, []byte(syndicate(d, rest)))
		return
	} else if rest == "search" {
		if d.Single || !d.share() && d.Policy.Discover != "on" {
			neutral(w, 404)
			return
		}
	} else if rest != "" {
		neutral(w, 404)
		return
	} else if d.Single {
		for _, p := range d.Pages {
			page = p
		}
	} else if p := d.Pages[d.Home]; p != nil && (d.share() || p.Policy.visible(d.Policy)) {
		page = p
	}
	index := page != nil && !d.share() && page.Policy.index(d.Policy)
	if page != nil && !e.intactWhile(page.Doc, func() bool { return r.Context().Err() == nil && e.allow(v, until) }) {
		neutral(w, 404)
		return
	}
	if index {
		filtered := project(v, d, true)
		if filtered.Pages[page.Source] != nil {
			d = filtered
			w.Header().Set("X-Robots-Tag", "index, follow")
		} else {
			index = false
		}
	}
	ctx := r.Context()
	if rest == "search" {
		select {
		case e.searches <- struct{}{}:
			defer func() { <-e.searches }()
		default:
			e.searchFailure(w, r, v, d, until, 429)
			return
		}
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 8*time.Second)
		defer cancel()
	}
	content, err := e.reader(ctx, d, page, rest == "search", r.URL.Query(), index, v.S.Settings.Zone)
	if err != nil {
		if rest == "search" && err == locked {
			e.searchFailure(w, r, v, d, until, 503)
			return
		}
		if rest == "search" && err == limited {
			e.searchFailure(w, r, v, d, until, 429)
			return
		}
		if rest == "search" && err == invalid {
			e.searchFailure(w, r, v, d, until, 422)
			return
		}
		neutral(w, 404)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	e.send(w, r, v, until, 200, []byte(content))
}
func (e *Engine) searchFailure(w http.ResponseWriter, r *http.Request, v View, d *Destination, until int64, code int) {
	message := "请使用不超过 80 个字符、10 个关键词，或重新选择有效的章节。"
	if code == 503 {
		message = "部分内容暂时无法核实。请稍后重试或联系分享者。"
	}
	if code == 429 {
		w.Header().Set("Retry-After", "3")
		message = "查找较忙或用时过长，请稍后再试，或缩小到所需章节。"
	}
	content := `<main class="gate"><strong class="brand"><b aria-hidden="true">灯</b>灯台</strong><h1>本次查找未完成</h1><p role="alert">` + message + `</p><form role="search" action="` + esc(d.URL) + `search"><label>关键词<input required autofocus maxlength="80" name="q"></label><button>重新查找</button></form><p><a href="` + esc(d.URL) + `">返回目录</a></p></main>`
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	e.send(w, r, v, until, code, []byte(shell("重新查找", "", content, "pine")))
}

func publicList(d *Destination) []*Page {
	var list []*Page
	for _, p := range d.Pages {
		if d.share() || p.Policy.visible(d.Policy) {
			list = append(list, p)
		}
	}
	sort.Slice(list, func(i, j int) bool {
		a, b := list[i], list[j]
		if d.Kind == "blog" {
			if a.Pinned != b.Pinned {
				return a.Pinned
			}
			if a.First != b.First {
				return a.First > b.First
			}
		}
		if a.Order != b.Order {
			return a.Order < b.Order
		}
		if a.First != b.First {
			return a.First < b.First
		}
		return a.Source < b.Source
	})
	if d.Kind == "blog" {
		return list
	}
	children := map[string][]*Page{}
	for _, p := range list {
		parent := d.Pages[p.Parent]
		k := ""
		if parent != nil && (d.share() || parent.Policy.visible(d.Policy)) {
			k = parent.Source
		}
		children[k] = append(children[k], p)
	}
	ordered := make([]*Page, 0, len(list))
	empty := sum(nil)
	var walk func(string, int)
	walk = func(k string, depth int) {
		if depth > 128 {
			return
		}
		for _, p := range children[k] {
			base := len(ordered)
			ordered = append(ordered, p)
			walk(p.Source, depth+1)
			if p.Body == empty && len(ordered) == base+1 {
				ordered = ordered[:base]
			}
		}
	}
	walk("", 0)
	return ordered
}
func syndicate(d *Destination, kind string) string {
	xml := `<?xml version="1.0" encoding="UTF-8"?>`
	if kind == "feed" {
		xml += `<rss version="2.0"><channel><title>` + esc(d.Name) + "</title><link>" + esc(d.URL) + "</link><description>" + esc(d.Intro) + "</description>"
	} else {
		xml += `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">`
		d = project(View{}, d, true)
	}
	var b strings.Builder
	b.WriteString(xml)
	for _, p := range publicList(d) {
		if kind == "feed" && p.Policy.feed(d.Policy) {
			fmt.Fprintf(&b, "<item><title>%s</title><link>%s</link><description>%s</description><pubDate>%s</pubDate></item>", esc(p.title()), esc(d.pageURL(p)), esc(p.Summary), time.UnixMilli(p.First).UTC().Format(time.RFC1123Z))
		}
		if kind == "sitemap" && p.Policy.index(d.Policy) {
			b.WriteString("<url><loc>" + esc(d.pageURL(p)) + "</loc></url>")
		}
	}
	if kind == "feed" {
		b.WriteString("</channel></rss>")
	} else {
		b.WriteString("</urlset>")
	}
	return b.String()
}
func writeOutline(b *strings.Builder, outline []Section) {
	if len(outline) == 0 {
		return
	}
	b.WriteString(`<details class="outline" open><summary>本页目录</summary>`)
	for _, h := range outline {
		b.WriteString(`<a href="#` + esc(h.ID) + `">` + esc(h.Text) + "</a>")
	}
	b.WriteString("</details>")
}
func link(d *Destination, p *Page) string {
	return `<a href="` + esc(d.pageURL(p)) + `">` + esc(p.title()) + `</a>`
}
func breadcrumb(d *Destination, p *Page) string {
	var path []string
	for a := d.Pages[p.Parent]; a != nil && len(path) < 128 && (d.share() || a.Policy.visible(d.Policy)); a = d.Pages[a.Parent] {
		path = append(path, link(d, a))
	}
	slices.Reverse(path)
	return strings.Join(path, " / ")
}

type searchData struct {
	Text    string
	Outline []Section
	Failed  bool
}

func (e *Engine) searchData(d *Destination, p *Page) searchData {
	if v, ok := e.corpus.Load(p.Body); ok {
		return v.(func() searchData)()
	}
	// Only the intrinsic text of this immutable body enters the recall cache.
	// Reference labels and file names are resolved separately by the authorized view.
	f := sync.OnceValue(func() searchData {
		if stored, ok := e.projection.load(p.Body); ok {
			return stored
		}
		raw, x := e.object(p.Body)
		if x != nil {
			return searchData{Failed: true}
		}
		intrinsic, plain := plainParagraph(raw)
		if !plain {
			r := e.renderApproved(raw, d, p, false, false)
			if r.Markup == "" && strings.TrimSpace(string(raw)) != "" {
				return searchData{Failed: true}
			}
			intrinsic = sectionText(r)
		}
		if intrinsic.Failed {
			return intrinsic
		}
		e.projection.save(p.Body, intrinsic)
		return intrinsic
	})
	actual, _ := e.corpus.LoadOrStore(p.Body, f)
	result := actual.(func() searchData)()
	if result.Failed || e.Small {
		e.corpus.Delete(p.Body)
	}
	return result
}

func writeSearch(b *strings.Builder, d *Destination, list []*Page, page *Page, q url.Values) {
	if d.Single || !d.share() && d.Policy.Discover != "on" {
		return
	}
	fmt.Fprintf(b, `<form role="search" action="%ssearch"><div class="query"><input type="search" list="suggestions" name="q" aria-label="搜索" placeholder="搜索标题与正文" value="%s" maxlength="80"><button>搜索</button></div>`, esc(d.URL), esc(q.Get("q")))
	if page != nil && page.Policy.visible(d.Policy) && d.Kind != "blog" {
		b.WriteString(`<label><input type="checkbox" name="in" value="` + esc(page.Access) + `">仅搜索本章</label>`)
	}
	b.WriteString(`</form><datalist id="suggestions">`)
	for _, item := range list[:min(12, len(list))] {
		b.WriteString(`<option value="` + esc(item.title()) + `"></option>`)
	}
	b.WriteString(`</datalist>`)
}

func writeReaderHeader(b *strings.Builder, d *Destination, list []*Page, page *Page, search bool, q url.Values) {
	b.WriteString(`<a class="skip" href="#content">跳到正文</a><header>`)
	switch {
	case d.Single:
		b.WriteString(`<span class="brand">独立分享</span>`)
	case d.Kind == "blog" && page == nil && !search:
		b.WriteString(`<h1 class="brand"><b aria-hidden="true">` + esc(d.Icon) + `</b>` + esc(d.Name) + `</h1>`)
	default:
		fmt.Fprintf(b, `<a class="brand" href="%s"><b aria-hidden="true">%s</b>%s</a>`, esc(d.URL), esc(d.Icon), esc(d.Name))
	}
	if d.Kind == "blog" {
		writeSearch(b, d, list, page, q)
		if d.Policy.Discover == "on" && d.Policy.Feed == "on" {
			b.WriteString(`<a class="rss" href="` + esc(d.URL) + `feed">RSS</a>`)
		}
	}
	b.WriteString(`<button id="mode" aria-label="切换明暗" title="切换明暗"><svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.7"/><path fill="currentColor" d="M12 3a9 9 0 0 0 0 18Z"/></svg></button></header><main class="layout">`)
	if !d.Single && d.Kind != "blog" && (len(list) > 0 || d.share() || d.Policy.Discover == "on") {
		b.WriteString(`<aside>`)
		writeSearch(b, d, list, page, q)
		if len(list) > 0 {
			writeDirectory(b, d, list, page, q)
		}
		b.WriteString(`</aside>`)
	}
	b.WriteString(`<section id="content" tabindex="-1">`)
}

func (e *Engine) reader(ctx context.Context, d *Destination, page *Page, search bool, q url.Values, index bool, zone string) (string, error) {
	list := publicList(d)
	var b strings.Builder
	loc, _ := time.LoadLocation(zone)
	date := func(t int64) string { return time.UnixMilli(t).In(loc).Format("2006.01.02") }
	title := d.Name
	head := ""
	writeReaderHeader(&b, d, list, page, search, q)
	if search || page == nil {
		if search {
			title = "搜索结果"
			if term := strings.TrimSpace(q.Get("q")); term != "" {
				title = term
			}
			if tag := q.Get("tag"); tag != "" {
				b.WriteString(`<small>标签 · #` + esc(tag) + `</small>`)
			} else if title != "搜索结果" {
				b.WriteString(`<small>搜索结果</small>`)
			}
			b.WriteString(`<h1>` + esc(title) + `</h1>`)
		} else {
			b.WriteString(`<div class="masthead">`)
			if kind := map[string]string{"wiki": "知识库", "manual": "使用手册", "share": "共享资料集"}[d.Kind]; kind != "" {
				b.WriteString(`<small>` + kind + `</small>`)
			}
			if d.Kind != "blog" {
				b.WriteString(`<h1>` + esc(d.Name) + `</h1>`)
			}
			if d.Intro != "" {
				b.WriteString(`<p class="intro">` + esc(d.Intro) + `</p>`)
			}
			if d.Kind == "manual" && len(list) > 0 {
				b.WriteString(`<a class="start" href="` + esc(d.pageURL(list[0])) + `">从第一章开始 →</a>`)
			}
			b.WriteString("</div>")
		}
		words := strings.Fields(normalized(q.Get("q")))
		if len(words) > 10 || utf8.RuneCountInString(q.Get("q")) > 80 {
			return "", invalid
		}
		scope := ""
		if search && q.Get("in") != "" {
			for _, p := range list {
				if p.Access == q.Get("in") {
					scope = p.Source
				}
			}
			if scope == "" {
				return "", invalid
			}
			b.WriteString(`<small>当前章节 · ` + link(d, d.Pages[scope]) + `</small><a class="all-chapters" href="?q=` + url.QueryEscape(q.Get("q")) + `">搜索全部章节</a>`)
		}
		if search && len(words) > 1 {
			b.WriteString("<small>结果需同时包含所有关键词。</small>")
		}
		var hits []*Page
		for i, p := range list {
			if search && i%16 == 0 && ctx.Err() != nil {
				return "", limited
			}
			if scope != "" && !p.under(scope) || search && q.Get("tag") != "" && !slices.Contains(p.Tags, q.Get("tag")) {
				continue
			}
			if search && len(words) > 0 {
				meta := normalized(p.title() + " " + p.Summary + " " + strings.Join(p.Tags, " "))
				intrinsic := e.searchData(d, p)
				if intrinsic.Failed {
					return "", locked
				}
				ok := true
				for _, word := range words {
					if !strings.Contains(meta, word) && !strings.Contains(intrinsic.Text, word) {
						ok = false
						break
					}
				}
				if !ok {
					continue
				}
			}
			hits = append(hits, p)
		}
		if search {
			fmt.Fprintf(&b, `<div class="results"><span role="status">%d 篇结果</span><a href="%s">返回首页</a></div>`, len(hits), esc(d.URL))
		}
		if len(hits) == 0 {
			if search {
				b.WriteString(`<p class="empty">没有匹配内容。请尝试更短的关键词，或返回首页。</p>`)
			} else {
				b.WriteString(`<p class="empty">暂无公开内容</p>`)
			}
		}
		start, _ := strconv.Atoi(q.Get("from"))
		if start < 0 || start > len(hits) {
			start = 0
		}
		if start > 0 && q.Get("v") != strconv.FormatInt(d.Revision, 10) {
			start = 0
			b.WriteString(`<p>内容已更新，从头显示。</p>`)
		}
		year := ""
		for n, p := range hits[start:min(len(hits), start+50)] {
			if d.Kind == "blog" && !search {
				y := date(p.First)[:4]
				if y != year {
					year = y
					b.WriteString(`<h2 class="year">` + year + ` 年归档</h2>`)
				}
			}
			b.WriteString(`<article class="row">`)
			if d.Kind == "blog" {
				published := date(p.First)
				b.WriteString(`<div class="published"><time datetime="` + strings.ReplaceAll(published, ".", "-") + `">` + published + `</time>`)
				if p.Pinned {
					b.WriteString(`<strong>置顶</strong>`)
				}
				b.WriteString(`</div>`)
			}
			b.WriteString(`<div class="entry">`)
			if d.Kind != "blog" {
				if trail := breadcrumb(d, p); trail != "" {
					b.WriteString(`<small>` + trail + `</small>`)
				}
			}
			if p.Cover != "" {
				i, _ := strconv.Atoi(p.Cover)
				if i >= 0 && i < len(p.Assets) {
					b.WriteString(`<img class="cover" loading="lazy" alt="" src="` + esc(filePath(d, p.Assets[i], "thumb")) + `">`)
				}
			}
			b.WriteString("<h2>")
			if d.Kind == "manual" && !search {
				fmt.Fprintf(&b, `<span class="chapter">%02d</span>`, start+n+1)
			}
			b.WriteString(link(d, p) + "</h2>")
			if p.Summary != "" {
				b.WriteString("<p>" + esc(p.Summary) + "</p>")
			}
			if d.Kind == "blog" {
				for _, tag := range p.Tags {
					b.WriteString(`<a class="tag" href="` + esc(d.URL) + `search?tag=` + url.QueryEscape(tag) + `">#` + esc(tag) + `</a>`)
				}
			}
			if search && len(words) > 0 {
				content := e.searchData(d, p)
				for _, section := range content.matches(words) {
					b.WriteString(`<a class="section-hit" href="` + esc(d.pageURL(p)) + "#" + esc(section.ID) + `">` + esc(section.Text) + "</a> ")
				}
			}
			b.WriteString("</div></article>")
		}
		if start+50 < len(hits) {
			q.Set("from", strconv.Itoa(start+50))
			q.Set("v", strconv.FormatInt(d.Revision, 10))
			b.WriteString(`<a class="next" href="?` + esc(q.Encode()) + `">下一页 →</a>`)
		}
	} else {
		title = page.title()
		render := e.render(d, page, false, index)
		if render.Markup == "" && page.Body != sum(nil) {
			return "", invalid
		}
		if index {
			head = `<meta property="og:title" content="` + esc(title) + `"><meta property="og:description" content="` + esc(page.Summary) + `">`
			if page.Cover != "" {
				i, _ := strconv.Atoi(page.Cover)
				if i >= 0 && i < len(page.Assets) {
					head += `<meta property="og:image" content="` + esc(filePath(d, page.Assets[i], "thumb")) + `">`
				}
			}
		}
		if d.Kind == "blog" && d.Policy.Discover == "on" {
			archive := d.URL
			if d.Home != "" {
				archive += "search"
			}
			b.WriteString(`<a class="archive" href="` + esc(archive) + `">← 全部文章</a>`)
		}
		b.WriteString(`<div class="article-head">`)
		if !d.Single {
			if trail := breadcrumb(d, page); trail != "" {
				b.WriteString(`<div class="trail">` + trail + `</div>`)
			}
		}
		b.WriteString(`<h1>` + esc(title) + `</h1>`)
		if d.Kind == "blog" {
			b.WriteString(`<small class="dates"><span>发布 ` + date(page.First) + `</span><span>修订 ` + date(page.Updated) + `</span></small>`)
		}
		if len(page.Tags) > 0 && !d.Single && (d.share() || page.Policy.visible(d.Policy)) {
			b.WriteString(`<div class="tags">`)
			for _, tag := range page.Tags {
				b.WriteString(`<a class="tag" href="` + esc(d.URL) + "search?tag=" + url.QueryEscape(tag) + `">#` + esc(tag) + "</a>")
			}
			b.WriteString(`</div>`)
		}
		address := d.pageURL(page)
		if d.Single {
			address = d.URL
		}
		b.WriteString(`<button class="copylink" data-link="` + esc(address) + `">复制本篇链接</button></div>`)
		writeOutline(&b, render.Outline)
		b.WriteString(`<article class="prose">` + render.Markup + "</article>")
		if len(render.Outline) > 0 {
			b.WriteString(`<button id="return-point" hidden>返回跳转前的位置</button>`)
		}
		if !d.Single {
			b.WriteString(`<footer><a class="home" href="` + esc(d.URL) + `">← 返回首页</a>`)
			for j, a := range list {
				if a == page {
					if j > 0 {
						b.WriteString("<p>上一篇　" + link(d, list[j-1]) + "</p>")
					}
					if j+1 < len(list) {
						b.WriteString("<p>下一篇　" + link(d, list[j+1]) + "</p>")
					}
				}
				if a.Parent == page.Source && (d.share() || page.Policy.visible(d.Policy)) {
					b.WriteString("<p>子页　" + link(d, a) + "</p>")
				}
				for _, ref := range a.Refs {
					if ref.Source == page.Source && refOK(d, ref) {
						b.WriteString("<p>引用此页　" + link(d, a) + "</p>")
						break
					}
				}
			}
			b.WriteString("</footer>")
		}

	}
	b.WriteString(`</section></main><dialog aria-label="图片预览"><button autofocus>关闭预览</button><img alt="放大预览"></dialog><p id="notice" role="status"></p>`)
	if search && ctx.Err() != nil {
		return "", limited
	}
	classes := d.Color + " " + d.Kind
	if d.Single {
		classes += " single"
	}
	return shell(title, head, b.String(), classes), nil
}

func writeDirectory(b *strings.Builder, d *Destination, list []*Page, current *Page, q url.Values) {
	const per = 100
	offset := 0
	if current != nil {
		for n, a := range list {
			if a == current {
				offset = n / per * per
				break
			}
		}
	}
	if value, err := strconv.Atoi(q.Get("directory")); err == nil && value > 0 && value <= (len(list)+per-1)/per {
		offset = (value - 1) * per
	}
	end := min(offset+per, len(list))
	b.WriteString(`<details id="nav" open><summary>章节目录</summary>`)
	if len(list) > per {
		part := func(page int, text string) {
			params := url.Values{}
			for _, key := range []string{"q", "in", "tag", "from", "v"} {
				if q.Has(key) {
					params.Set(key, q.Get(key))
				}
			}
			params.Set("directory", strconv.Itoa(page))
			fmt.Fprintf(b, `<a href="?%s#nav">%s</a>`, esc(params.Encode()), text)
		}
		b.WriteString(`<div class="directory-pages">`)
		if offset > 0 {
			part(offset/per, "上一段")
		}
		fmt.Fprintf(b, `<small>%d–%d / %d</small>`, offset+1, end, len(list))
		if end < len(list) {
			part(offset/per+2, "下一段")
		}
		b.WriteString(`</div>`)
	}
	b.WriteString(`<nav aria-label="章节目录">`)
	// At a segment boundary render the approved ancestors as context. Never
	// synthesize missing or undiscoverable ancestor titles from the source.
	branch := list[offset:end]
	if len(branch) > 0 && offset > 0 {
		var ancestors []*Page
		for a := d.Pages[branch[0].Parent]; a != nil && len(ancestors) < 128 && (d.share() || a.Policy.visible(d.Policy)); a = d.Pages[a.Parent] {
			ancestors = append(ancestors, a)
		}
		slices.Reverse(ancestors)
		branch = append(ancestors, branch...)
	}
	for _, p := range branch {
		level := strings.Count(breadcrumb(d, p), "<a ")
		active := ""
		if p == current {
			active = ` aria-current="page"`
		}
		fmt.Fprintf(b, `<a href="%s" class="level%d"%s>%s</a>`, esc(d.pageURL(p)), level, active, esc(p.title()))
	}
	b.WriteString(`</nav></details>`)
}
