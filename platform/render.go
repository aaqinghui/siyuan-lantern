package main

import (
	"bytes"
	"encoding/base64"
	"fmt"
	"html"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/yuin/goldmark"
	"github.com/yuin/goldmark/extension"
	dom "golang.org/x/net/html"
	"golang.org/x/text/unicode/norm"
)

var markdown = goldmark.New(goldmark.WithExtensions(extension.Table, extension.TaskList, extension.Strikethrough))
var safeTags = strings.Fields("p em strong del blockquote ul ol li table thead th tbody tr td pre code br hr h1 h2 h3 h4 h5 h6")
var lang = regexp.MustCompile("^(language-)[a-zA-Z0-9_+-]{1,40}$")

func esc(s string) string        { return html.EscapeString(s) }
func normalized(s string) string { return strings.ToLower(norm.NFKC.String(s)) }
func excerpt(s string, n int) string {
	s = strings.Join(strings.Fields(s), " ")
	if utf8.RuneCountInString(s) > n {
		return string([]rune(s)[:n]) + "…"
	}
	return s
}
func attr(node *dom.Node, k string) string {
	for _, a := range node.Attr {
		if a.Key == k {
			return a.Val
		}
	}
	return ""
}
func plain(node *dom.Node) string {
	if node.Type == dom.TextNode {
		return node.Data
	}
	var s strings.Builder
	for n := node.FirstChild; n != nil; n = n.NextSibling {
		s.WriteString(plain(n))
	}
	return s.String()
}
func filePath(d *Destination, a Asset, purpose string) string {
	k := map[string]string{"view": a.View, "download": a.Download, "thumb": a.Thumb}[purpose]
	return d.URL + "file/" + purpose + "/" + k
}

type Section struct {
	Text, ID string
	Offset   int
}
type Render struct {
	Markup, Text string
	Outline      []Section
}

func (e *Engine) preview(d *Destination, p *Page) string { return e.render(d, p, true, false).Markup }
func (e *Engine) render(d *Destination, p *Page, preview, indexOnly bool) Render {
	raw, x := e.object(p.Body)
	if x != nil {
		return Render{}
	}
	return e.renderApproved(raw, d, p, preview, indexOnly)
}
func (e *Engine) renderApproved(raw []byte, d *Destination, p *Page, preview, indexOnly bool) Render {
	var buf bytes.Buffer
	if markdown.Convert(raw, &buf) != nil {
		return Render{}
	}
	tree, x := dom.Parse(&buf)
	if x != nil {
		return Render{}
	}
	var body, text strings.Builder
	var outline []Section
	used := map[string]int{}
	var emit func(*dom.Node, int)
	emit = func(n *dom.Node, depth int) {
		if depth > 120 {
			return
		}
		switch n.Type {
		case dom.TextNode:
			s := n.Data
			text.WriteString(slotRE.ReplaceAllString(s, " "))
			text.WriteString(" ")

			for {
				loc := slotRE.FindStringSubmatchIndex(s)
				if loc == nil {
					body.WriteString(esc(s))
					break
				}
				body.WriteString(esc(s[:loc[0]]))
				idx, _ := strconv.Atoi(s[loc[4]:loc[5]])
				if s[loc[2]:loc[3]] == "ref" {
					if idx >= len(p.Refs) {
						body.WriteString("未公开引用")
					} else {
						ref := p.Refs[idx]
						a := d.Pages[ref.Source]
						if refOK(d, ref) && (!indexOnly || a.Policy.index(d.Policy)) {
							label := a.title()
							if ref.Block != "" {
								label = a.Snippets[ref.Block]
							}
							if preview {
								body.WriteString("<strong>" + esc(label) + "</strong>")
							} else {
								body.WriteString("<a class=\"ref\" href=\"" + esc(d.pageURL(a)) + "\">" + esc(label) + "</a>")
							}
						} else {
							body.WriteString("<span class=\"muted\">未公开引用</span>")
						}
					}
				} else if idx < len(p.Assets) {
					a := p.Assets[idx]
					name := esc(a.Name)
					u := esc(filePath(d, a, "view"))
					if preview {
						if a.Small != "" {
							if b, err := e.object(a.Small); err == nil {
								body.WriteString(previewImage(b, name))
							}
						}
						body.WriteString("<small>附件 · " + name + "</small>")
					} else {
						if a.Small != "" {
							body.WriteString("<a class=\"zoom\" href=\"" + u + "\"><img loading=\"lazy\" src=\"" + u + "\" alt=\"" + name + "\"></a>")
						} else if strings.HasPrefix(a.Type, "video/") {
							body.WriteString("<video controls preload=\"metadata\" src=\"" + u + "\"></video>")
						} else if strings.HasPrefix(a.Type, "audio/") {
							body.WriteString("<audio controls preload=\"metadata\" src=\"" + u + "\"></audio>")
						}
						fmt.Fprintf(&body, "<a class=\"download\" download href=\"%s\">下载 %s · %s · %d B</a>", esc(filePath(d, a, "download")), name, esc(a.Type), a.Size)
					}
				}
				s = s[loc[1]:]
			}
			return
		case dom.CommentNode:
			body.WriteString("<span class=\"muted\">已省略不支持的内容</span>")
			return
		case dom.ElementNode:
			tag := n.Data
			switch tag {
			case "img":
				body.WriteString("已省略外部图片")
				return
			case "input":
				if attr(n, "type") == "checkbox" {
					mark := "☐"
					for _, a := range n.Attr {
						if a.Key == "checked" {
							mark = "☑"
						}
					}
					body.WriteString(mark + " ")
				}
				return
			case "a":
				u, x := url.Parse(attr(n, "href"))
				if x == nil && u.Scheme == "https" && u.Host != "" && u.User == nil && !preview {
					body.WriteString("<a rel=\"noreferrer noopener nofollow\" target=\"_blank\" href=\"" + esc(u.String()) + "\">")
					defer body.WriteString(" ↗</a>")
				}
			default:
				if slices.Contains(safeTags, tag) {
					extra := ""
					if tag == "code" && lang.MatchString(attr(n, "class")) {
						extra = " class=\"" + attr(n, "class") + "\""
					}
					if tag == "table" {
						body.WriteString("<div tabindex=\"0\" class=\"scroll\">")
						defer body.WriteString("</div>")
					}
					if tag == "pre" && !preview {
						body.WriteString("<div class=\"code\"><button class=\"copycode\">复制代码</button>")
						defer body.WriteString("</div>")
					}
					if len(tag) == 2 && tag[0] == 'h' && tag[1] >= '1' && tag[1] <= '6' {
						title := slotRE.ReplaceAllString(plain(n), "")
						used[title]++
						anchor := "h-" + sum([]byte(title + strconv.Itoa(used[title])))[:14]
						extra = " id=\"" + anchor + "\""
						outline = append(outline, Section{Text: title, ID: anchor, Offset: text.Len()})
						if tag != "h6" {
							tag = "h" + strconv.Itoa(int(tag[1]-'0')+1)
						}
					}
					body.WriteString("<" + tag + extra + ">")
					if tag != "hr" && tag != "br" {
						defer body.WriteString("</" + tag + ">")
					}
				}
			}
		}
		for c := n.FirstChild; c != nil; c = c.NextSibling {
			emit(c, depth+1)
		}
	}
	emit(tree, 0)
	return Render{body.String(), text.String(), outline}
}
func previewImage(b []byte, name string) string {
	return "<img alt=\"" + name + "\" src=\"data:image/png;base64," + base64.StdEncoding.EncodeToString(b) + "\">"
}
