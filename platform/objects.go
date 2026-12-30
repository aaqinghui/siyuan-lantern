package main

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"image"
	_ "image/gif"
	_ "image/jpeg"
	"image/png"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

const maxFile = 64 << 20
const chunkSize = 1 << 20

type Upload struct {
	Name, Hash string
	Size       int64
}
type Material struct {
	Selections                                                    []DynamicSelection `json:",omitempty"`
	SourceTitleMark                                               string             `json:",omitempty"`
	SourceOrderMark                                               string             `json:",omitempty"`
	RelaxRefs                                                     []string           `json:",omitempty"`
	Edits                                                         []string           `json:",omitempty"`
	TitleFixed                                                    bool               `json:",omitempty"`
	Tables                                                        []FrozenTable
	Snippets                                                      map[string]string
	Source, Title, Markdown, Alias, Parent, Summary, Cover, Stamp string
	Ancestors, Tags, Blocks                                       []string
	Order                                                         int
	Files                                                         []Upload
	Refs                                                          []Reference
}

// All readers pin the same regular file after checking its identity and size.
// Whole-object consumers still need bytes, integrity-only callers share one buffer.
func (e *Engine) openObject(hash string) (*os.File, int, error) {
	if !hashRE.MatchString(hash) {
		return nil, 0, invalid
	}
	path := filepath.Join(e.Data, "objects", hash)
	st, err := os.Lstat(path)
	if err != nil || !st.Mode().IsRegular() || st.Size() < 0 || st.Size() > maxFile {
		return nil, 0, invalid
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, 0, invalid
	}
	actual, err := f.Stat()
	if err != nil || !os.SameFile(st, actual) || actual.Size() != st.Size() {
		f.Close()
		return nil, 0, invalid
	}
	return f, int(st.Size()), nil
}

const assetSegment = 32 << 10

func scanObject(f *os.File, size int, hash string, buf []byte, allowed func() bool, blocks [][sha256.Size]byte) error {
	digest := sha256.New()
	for offset := 0; offset < size; offset += assetSegment {
		if allowed != nil && !allowed() {
			return denied
		}
		data := buf[:min(assetSegment, size-offset)]
		if _, err := io.ReadFull(f, data); err != nil {
			return invalid
		}
		digest.Write(data)
		if blocks != nil {
			blocks[offset/assetSegment] = sha256.Sum256(data)
		}
	}
	if n, err := f.Read(buf[:1]); n != 0 || err != io.EOF || fmt.Sprintf("%x", digest.Sum(nil)) != hash {
		return invalid
	}
	return nil
}

func (e *Engine) intactObject(hash string, buf []byte, allowed func() bool) bool {
	if allowed != nil && !allowed() {
		return false
	}
	f, size, err := e.openObject(hash)
	if err != nil {
		return false
	}
	defer f.Close()
	return scanObject(f, size, hash, buf, allowed, nil) == nil
}

func (e *Engine) object(hash string) ([]byte, error) {
	f, size, err := e.openObject(hash)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	b := make([]byte, size)
	if _, err = io.ReadFull(f, b); err != nil {
		return nil, invalid
	}
	var tail [1]byte
	if n, x := f.Read(tail[:]); n != 0 || x != io.EOF || sum(b) != hash {
		return nil, invalid
	}
	return b, nil
}

func (e *Engine) saveObject(b []byte) (string, error) {
	if len(b) > maxFile {
		return "", invalid
	}
	h := sum(b)
	if e.intactObject(h, make([]byte, assetSegment), nil) {
		return h, nil
	}
	return h, privateFile(filepath.Join(e.Data, "objects"), h, b)
}
func (e *Engine) stageDir(actor, op string) string {
	return filepath.Join(e.Data, "staging", sum([]byte(key(actor, op))))
}
func (e *Engine) upload(p Principal, r *http.Request) (any, error) {
	q := r.URL.Query()
	op, h := q.Get("op"), q.Get("hash")
	i, x := strconv.Atoi(q.Get("part"))
	if x != nil || i < 0 || i >= maxFile/chunkSize || !hashRE.MatchString(h) || !keyRE.MatchString(op) {
		return nil, invalid
	}
	v, t, x := e.read()
	if x != nil {
		return nil, x
	}
	o := v.S.Ops[key(p.ID, op)]
	if o == nil || o.State != "ready" || o.Until <= t || !validBase(v.S, o) {
		return nil, conflict
	}
	b, x := io.ReadAll(io.LimitReader(r.Body, chunkSize+1))
	if x != nil || len(b) > chunkSize || len(b) == 0 {
		return nil, invalid
	}
	dir := e.stageDir(p.ID, op)
	part := fmt.Sprintf("%s-%d", h, i)
	e.files.Lock()
	defer e.files.Unlock()
	if x = os.MkdirAll(dir, 0700); x != nil {
		return nil, locked
	}
	if old, x := os.ReadFile(filepath.Join(dir, part)); x == nil {
		if !bytes.Equal(old, b) {
			return nil, conflict
		}
	} else {
		entries, _ := os.ReadDir(dir)
		if len(entries) >= 512 {
			return nil, invalid
		}
		if x = privateFile(dir, part, b); x != nil {
			return nil, locked
		}
	}
	return M{"Part": i}, nil
}
func (e *Engine) materialize(actor, op string, f Upload) (Asset, error) {
	a := Asset{Name: f.Name, InputHash: f.Hash}
	if f.Size < 1 || f.Size > maxFile || !hashRE.MatchString(f.Hash) || f.Name == "" || len(f.Name) > 200 || strings.ContainsAny(f.Name, "/\\\x00\r\n") {
		return a, invalid
	}
	b := make([]byte, 0, int(f.Size))
	for i := 0; int64(len(b)) < f.Size; i++ {
		part, x := os.ReadFile(filepath.Join(e.stageDir(actor, op), fmt.Sprintf("%s-%d", f.Hash, i)))
		if x != nil || len(part) != int(min(int64(chunkSize), f.Size-int64(len(b)))) {
			return a, &fault{422, "missing", "必要附件未传齐，请核实原任务并补传。"}
		}
		b = append(b, part...)
	}
	if sum(b) != f.Hash {
		return a, conflict
	}
	mime := http.DetectContentType(b)
	ext := strings.ToLower(filepath.Ext(f.Name))
	switch mime {
	case "image/png", "image/jpeg", "image/gif":
		if !slices.Contains([]string{".png", ".jpg", ".jpeg", ".gif"}, ext) {
			return a, invalid
		}
		cfg, _, x := image.DecodeConfig(bytes.NewReader(b))
		if x != nil || cfg.Width < 1 || cfg.Height < 1 || int64(cfg.Width)*int64(cfg.Height) > 16000000 {
			return a, invalid
		}
		img, _, x := image.Decode(bytes.NewReader(b))
		if x != nil {
			return a, invalid
		}
		var buf bytes.Buffer
		if png.Encode(&buf, img) != nil {
			return a, invalid
		}
		b = buf.Bytes()
		mime = "image/png"
		w := min(480, cfg.Width)
		h := max(1, cfg.Height*w/cfg.Width)
		small := image.NewRGBA(image.Rect(0, 0, w, h))
		for y := 0; y < h; y++ {
			for x := 0; x < w; x++ {
				small.Set(x, y, img.At(x*cfg.Width/w, y*cfg.Height/h))
			}
		}
		var thumb bytes.Buffer
		if png.Encode(&thumb, small) != nil {
			return a, invalid
		}
		a.Small, x = e.saveObject(thumb.Bytes())
		if x != nil {
			return a, x
		}
		a.Thumb = id()
	case "video/mp4", "video/webm", "audio/mpeg", "audio/wave", "audio/ogg", "application/ogg":
		if !slices.Contains([]string{".mp4", ".webm", ".mp3", ".wav", ".ogg", ".m4a"}, ext) {
			return a, invalid
		}
	case "application/pdf":
		if ext != ".pdf" {
			return a, invalid
		}
	default:
		if !slices.Contains([]string{".txt", ".md", ".csv"}, ext) || !utf8.Valid(b) || !strings.HasPrefix(mime, "text/plain") {
			return a, &fault{422, "type", "不支持此附件。请使用图片、文本、PDF 或常见音视频。"}
		}
		mime = "text/plain"
	}
	a.View = id()
	a.Download = id()
	a.Size = int64(len(b))
	a.Type = mime
	var x error
	a.Hash, x = e.saveObject(b)
	return a, x
}

var sourceLeak = regexp.MustCompile(`(?i)(?:\d{14}-[a-z0-9]{7}|siyuan:|(?:^|[\s(/])assets/|\(\(|\{\{|<script|<iframe|javascript:|file://|\{:\s|custom-(?:private|draft|exclude))`)
var slotRE = regexp.MustCompile(`\[\[(file|ref):([0-9]+)\]\]`)

func (e *Engine) prepare(actor, op string, m Material) (Doc, error) {
	if (m.SourceTitleMark != "" && !hashRE.MatchString(m.SourceTitleMark)) || (m.SourceOrderMark != "" && !hashRE.MatchString(m.SourceOrderMark)) || len(m.RelaxRefs) > len(m.Refs) {
		return Doc{}, invalid
	}
	doc := Doc{SourceTitleMark: m.SourceTitleMark, SourceOrderMark: m.SourceOrderMark, TitleFixed: m.TitleFixed, Source: m.Source, Title: strings.TrimSpace(m.Title), Alias: m.Alias, Parent: m.Parent, Order: m.Order, Ancestors: m.Ancestors, Tags: m.Tags, Summary: m.Summary, Blocks: m.Blocks, Stamp: m.Stamp, Cover: m.Cover}
	if !keyRE.MatchString(m.Source) || doc.Title == "" || len(doc.Title) > 500 || len(m.Markdown) > 2<<20 || len(m.Files) > 64 || len(m.Refs) > 512 || len(m.Ancestors) > 128 || len(m.Summary) > 2000 || len(m.Tags) > 40 || len(m.Blocks) > 15000 {
		return doc, invalid
	}
	if sourceLeak.MatchString(strings.Join([]string{m.Title, m.Markdown, m.Summary, strings.Join(m.Tags, " ")}, "\n")) {
		return doc, &fault{422, "private", "检测到未处理的来源标记、路径或活动内容。请在思源中核对后重试。"}
	}
	if m.Alias != "" && !aliasRE.MatchString(m.Alias) {
		return doc, invalid
	}
	if m.Parent != "" && !slices.Contains(m.Ancestors, m.Parent) || slices.Contains(m.Ancestors, m.Source) {
		return doc, invalid
	}
	for _, k := range append(slices.Clone(m.Ancestors), m.Blocks...) {
		if !keyRE.MatchString(k) {
			return doc, invalid
		}
	}
	if len(m.Snippets) > len(m.Blocks) {
		return doc, invalid
	}
	for k, text := range m.Snippets {
		if !slices.Contains(m.Blocks, k) || len(text) > 512 || text == "" || strings.ContainsAny(text, "<>[]{}") || sourceLeak.MatchString(text) || !strings.Contains(m.Markdown, text) {
			return doc, invalid
		}
	}
	doc.Snippets = m.Snippets
	for _, r := range m.Refs {
		if !keyRE.MatchString(r.Source) || r.Block != "" && !keyRE.MatchString(r.Block) {
			return doc, invalid
		}
		doc.Refs = append(doc.Refs, Reference{Source: r.Source, Block: r.Block, Required: r.Required})
	}
	for _, u := range m.Files {
		if sourceLeak.MatchString(u.Name) {
			return doc, invalid
		}
		a, x := e.materialize(actor, op, u)
		if x != nil {
			return doc, x
		}
		doc.Assets = append(doc.Assets, a)
	}
	for _, v := range slotRE.FindAllStringSubmatch(m.Markdown, -1) {
		idx, x := strconv.Atoi(v[2])
		if x != nil || idx < 0 || v[1] == "ref" && idx >= len(m.Refs) || v[1] == "file" && idx >= len(m.Files) {
			return doc, invalid
		}
	}
	if m.Cover != "" {
		i, x := strconv.Atoi(m.Cover)
		if x != nil || i < 0 || i >= len(doc.Assets) || doc.Assets[i].Small == "" {
			return doc, invalid
		}
	}
	text, proofs, err := staticTables(m.Markdown, m.Tables)
	if err != nil {
		return doc, err
	}
	if err := validateSelections(m); err != nil {
		return doc, err
	}
	doc.Selections = m.Selections
	// Compare the same pre-expansion Markdown in the plugin and server. The
	// public immutable object and search projection still include rendered cells.
	doc.SourceBodyMark = sum([]byte(m.Markdown))
	doc.TableEvidence = proofs
	var x error
	doc.Body, x = e.saveObject([]byte(text))
	return doc, x
}
func hashes(p Doc) []string {
	out := []string{p.Body}
	for _, a := range p.Assets {
		out = append(out, a.Hash)
		if a.Small != "" {
			out = append(out, a.Small)
		}
	}
	return out
}
func reachable(s *State, now int64, except string) map[string]bool {
	keep := map[string]bool{}
	for k, d := range s.Dest {
		if k != except {
			for _, p := range d.Pages {
				for _, h := range hashes(p.Doc) {
					keep[h] = true
				}
			}
		}
	}
	for _, op := range s.Ops {
		if op.Until > now && op.State == "review" && op.Target != except {
			for _, a := range op.Docs {
				for _, h := range hashes(a) {
					keep[h] = true
				}
			}
		}
	}
	return keep
}
func (e *Engine) cleanSite(s *State, d *Destination, t int64) error {
	e.files.Lock()
	defer e.files.Unlock()
	keep := reachable(s, t, d.ID)
	for _, a := range d.Pages {
		for _, h := range hashes(a.Doc) {
			if !keep[h] && hashRE.MatchString(h) {
				if x := os.Remove(filepath.Join(e.Data, "objects", h)); x != nil && !errors.Is(x, os.ErrNotExist) {
					return x
				}
			}
		}
	}
	return nil
}
