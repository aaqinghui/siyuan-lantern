package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"os"
	"slices"
	"strings"
	"sync"
)

// Only normalized text intrinsic to a body is projected. No route, grant,
// title override, referenced label, ranking or visitor result is stored here.
// A process-private, unlinked file avoids parsing all Markdown on a cold
// query. Corrupt or missing projections fall back to the approved body.
type searchIndex struct {
	mu      sync.Mutex
	file    *os.File
	offset  int64
	limit   int64
	entries sync.Map
}
type record struct {
	offset   int64
	size     int
	checksum [32]byte
}

func (idx *searchIndex) open(root string) {
	f, x := os.CreateTemp(root, ".search-*")
	if x != nil {
		return
	}
	if os.Remove(f.Name()) != nil {
		f.Close()
		return
	}
	idx.file = f
}
func (idx *searchIndex) close() {
	idx.mu.Lock()
	defer idx.mu.Unlock()
	if idx.file != nil {
		idx.file.Close()
	}
}
func (idx *searchIndex) save(key string, data searchData) {
	if idx.file == nil {
		return
	}
	heading, x := json.Marshal(data.Outline)
	if x != nil || len(heading) > 1<<20 || len(data.Text) > 3<<20 {
		return
	}
	raw := make([]byte, 4+len(heading)+len(data.Text))
	binary.LittleEndian.PutUint32(raw, uint32(len(heading)))
	copy(raw[4:], heading)
	copy(raw[4+len(heading):], data.Text)
	h := sha256.Sum256(raw)
	idx.mu.Lock()
	defer idx.mu.Unlock()
	limit := idx.limit
	if limit == 0 {
		limit = 512 << 20
	}
	if idx.offset+int64(len(raw)) > limit {
		return
	}
	if _, ok := idx.entries.Load(key); ok {
		return
	}
	n, x := idx.file.WriteAt(raw, idx.offset)
	if x == nil && n == len(raw) {
		idx.entries.Store(key, record{idx.offset, n, h})
		idx.offset += int64(n)
	}
}
func (idx *searchIndex) load(key string) (searchData, bool) {
	entry, ok := idx.entries.Load(key)
	if !ok {
		return searchData{}, false
	}
	r := entry.(record)
	raw := make([]byte, r.size)
	if _, x := idx.file.ReadAt(raw, r.offset); x != nil || sha256.Sum256(raw) != r.checksum {
		idx.entries.Delete(key)
		return searchData{}, false
	}
	size := int(binary.LittleEndian.Uint32(raw))
	var headings []Section
	if size > len(raw)-4 || json.Unmarshal(raw[4:4+size], &headings) != nil {
		return searchData{}, false
	}
	return searchData{Text: string(raw[4+size:]), Outline: headings}, true
}
func (e *Engine) warm() {
	v, _, x := e.read()
	if x != nil {
		return
	}
	for _, d := range v.S.Dest {
		for _, a := range d.Pages {
			if a.Hold == "" && a.Approved {
				e.searchData(d, a)
			}
		}
	}
}

// A single text paragraph without any Markdown control characters cannot
// introduce a heading, asset, entity, reference, or hidden fragment. It can
// be indexed directly. Any ambiguity takes the same path as the reader.
func plainParagraph(raw []byte) (searchData, bool) {
	if len(raw) == 0 || raw[0] == ' ' || raw[len(raw)-1] == ' ' {
		return searchData{}, false
	}
	text := string(raw)
	canonical := true
	for _, r := range text {
		switch {
		case r >= 'a' && r <= 'z', r >= '0' && r <= '9', r == ' ', r >= 0x4e00 && r <= 0x9fff, r == '。', r == '、':
		case r < 128 && !(r >= 'A' && r <= 'Z') || r == 0xfffd:
			return searchData{}, false
		default:
			canonical = false
		}
	}
	if !canonical {
		text = normalized(text)
	}
	return searchData{Text: text}, true
}

// Normalize at the same boundaries as the sanitized renderer. Unicode
// compatibility forms can change byte length, so raw offsets cannot be
// applied to the normalized string.
func sectionText(r Render) searchData {
	if len(r.Outline) == 0 {
		return searchData{Text: normalized(r.Text)}
	}
	outline := slices.Clone(r.Outline)
	var b strings.Builder
	b.Grow(len(r.Text))
	at := 0
	for i, s := range outline {
		if s.Offset < at || s.Offset > len(r.Text) {
			return searchData{Failed: true}
		}
		b.WriteString(normalized(r.Text[at:s.Offset]))
		outline[i].Offset = b.Len()
		at = s.Offset
	}
	b.WriteString(normalized(r.Text[at:]))
	return searchData{Text: b.String(), Outline: outline}
}

func (s searchData) matches(words []string) []Section {
	var result []Section
	for i, h := range s.Outline {
		end := len(s.Text)
		if i+1 < len(s.Outline) {
			end = s.Outline[i+1].Offset
		}
		if h.Offset < 0 || h.Offset > end || end > len(s.Text) || strings.TrimSpace(h.Text) == "" {
			continue
		}
		if slices.ContainsFunc(words, func(w string) bool { return strings.Contains(s.Text[h.Offset:end], w) }) {
			result = append(result, h)
			if len(result) == 3 {
				break
			}
		}
	}
	return result
}
