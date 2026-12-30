package main

import (
	"slices"
	"strconv"
)

// Reviewing a subset must not detach other chapters or clear fields that
// the author did not edit. Resolve defaults against this destination only.
func mergeReview(d *Destination, i Intent, m Material, doc *Doc) error {
	var previous *Page
	if d != nil {
		previous = d.Pages[m.Source]
	}
	if err := mergeDependencies(previous, i, m, doc); err != nil {
		return err
	}
	if d == nil {
		return nil
	}
	if previous == nil {
		if doc.Parent == "" {
			doc.Parent = d.nearestParent(*doc, i.Sources)
		}
		return nil
	}
	if err := guardSelectionEdit(previous, m, doc); err != nil {
		return err
	}
	changed := func(field string) bool { return slices.Contains(m.Edits, field) }
	if !changed("title") && !doc.TitleFixed && previous.TitleFixed {
		doc.Title = previous.Title
		doc.TitleFixed = true
	}
	if !changed("summary") && doc.Summary == "" {
		doc.Summary = previous.Summary
	}
	if !changed("tags") && len(doc.Tags) == 0 {
		doc.Tags = slices.Clone(previous.Tags)
	}
	if !changed("order") && (m.Edits != nil || m.Order == 0) {
		doc.Order = previous.Order
	}
	if slices.Equal(previous.Ancestors, doc.Ancestors) && !changed("parent") {
		if previous.Parent != "" || doc.Parent == "" {
			doc.Parent = previous.Parent
		}
	} else if doc.Parent == "" && !changed("parent") {
		doc.Parent = d.nearestParent(*doc, i.Sources)
	}
	if previous.Cover != "" && doc.Cover == "" && !changed("cover") {
		idx, x := strconv.Atoi(previous.Cover)
		if x != nil || idx < 0 || idx >= len(previous.Assets) {
			return review
		}
		old := previous.Assets[idx]
		match := slices.IndexFunc(doc.Assets, func(a Asset) bool {
			return a.Small != "" && a.Name == old.Name && a.Hash == old.Hash && (old.InputHash == "" || a.InputHash == old.InputHash)
		})
		if match < 0 {
			return &fault{409, "cover", "原封面已移除或换件，请明确选择新封面或清除原封面后重新预览。"}
		}
		doc.Cover = strconv.Itoa(match)
	}
	return nil
}
func (d *Destination) nearestParent(doc Doc, selected []string) string {
	for j := len(doc.Ancestors) - 1; j > 0; j-- {
		k := doc.Ancestors[j]
		a := d.Pages[k]
		if slices.Contains(selected, k) || a != nil && a.Hold == "" && a.Approved && (d.share() || a.Policy.visible(d.Policy)) {
			return k
		}
	}
	return ""
}
func (d *Destination) canExpand(root string) bool {
	sc := d.Scopes[root]
	return sc != nil && sc.Kind == "doc" && d.Pages[root] != nil && !d.Single && !d.fixed() && (d.Status == "live" || d.Status == "draft")
}
func (d *Destination) expand(root string, n int64) {
	sc := d.Scopes[root]
	sc.Kind = "tree"
	sc.Mode = "manual"
	sc.Owner = ""
	sc.Epoch++
	sc.Started = n
	sc.Baseline = map[string]string{}
	for k, p := range d.Pages {
		if p.Primary == root {
			sc.Baseline[k] = p.Signature
		}
	}
}
func fileDifference(old, next *Page) []string {
	out := []string{}
	seen := make([]bool, len(next.Assets))
	for _, a := range old.Assets {
		match := -1
		for j, b := range next.Assets {
			if seen[j] || a.Name != b.Name {
				continue
			}
			match = j
			if a.Hash == b.Hash && a.InputHash == b.InputHash {
				break
			}
		}
		if match < 0 {
			out = append(out, "移除 · "+a.Name)
			continue
		}
		b := next.Assets[match]
		seen[match] = true
		if a.Hash != b.Hash || a.InputHash != b.InputHash || a.Type != b.Type {
			out = append(out, "同名换件 · "+a.Name+" · "+assetFingerprint(a)+" → "+assetFingerprint(b))
		}
	}
	for j, b := range next.Assets {
		if !seen[j] {
			out = append(out, "新增 · "+b.Name)
		}
	}
	return out
}
func assetFingerprint(a Asset) string {
	key := a.InputHash
	if key == "" {
		key = a.Hash
	}
	return key[:min(12, len(key))]
}

// Compare opaque reference identities. The device never needs an inaccessible
// target's title, workspace path, historical access key or full reference row.
func referenceKey(r Reference) string {
	k := r.Block
	if k == "" {
		k = r.Source
	}
	return sum([]byte("relation:" + k))
}

func requiredRefs(page *Page) []string {
	keys := []string{}
	if page != nil {
		for _, r := range page.Refs {
			if r.Required {
				k := referenceKey(r)
				if !slices.Contains(keys, k) {
					keys = append(keys, k)
				}
			}
		}
	}
	return keys
}

func mergeDependencies(previous *Page, i Intent, m Material, next *Doc) error {
	keep := requiredRefs(previous)
	relax := map[string]bool{}
	for _, k := range m.RelaxRefs {
		if i.Auto || !slices.Contains(keep, k) || relax[k] {
			return review
		}
		relax[k] = true
	}
	// Multiple occurrences of one block are a single authorization decision.
	explicit := map[string]bool{}
	for _, r := range next.Refs {
		if r.Required {
			explicit[referenceKey(r)] = true
		}
	}
	used := map[string]bool{}
	for j, r := range next.Refs {
		k := referenceKey(r)
		if relax[k] {
			if explicit[k] {
				return review
			}
			used[k] = true
		} else if explicit[k] || slices.Contains(keep, k) {
			next.Refs[j].Required = true
		}
	}
	if len(used) != len(relax) {
		return review
	}
	return nil
}

func relationshipPreview(d *Destination, a *Page, previous *Destination) []M {
	var old *Page
	if previous != nil {
		old = previous.Pages[a.Source]
	}
	required := requiredRefs(old)
	out := []M{}
	for j, r := range a.Refs {
		name := "未公开引用"
		var version int64
		if refOK(d, r) {
			target := d.Pages[r.Source]
			name, version = target.title(), target.Version
			if previous != nil {
				prior := previous.Pages[r.Source]
				if prior != nil && prior.Hold == "" && prior.Signature == target.Signature && slices.Equal(prior.Refs, target.Refs) && slices.Equal(prior.Roots, target.Roots) {
					version = prior.Version
				}
			}
		}
		out = append(out, M{"Number": j + 1, "Title": name, "Version": version, "Block": r.Block != "", "Required": r.Required, "Downgraded": !r.Required && slices.Contains(required, referenceKey(r))})
	}
	return out
}

func guardSelectionEdit(old *Page, m Material, doc *Doc) error {
	if slices.Contains(m.Edits, "dynamic") {
		return nil
	}
	// A re-read can change cell values, never the approved set of cells.
	// A missing or different selection needs a deliberate author edit.
	if len(old.TableEvidence) > 0 && len(old.Selections) == 0 && len(m.Tables) == 0 {
		return review
	}
	for _, prior := range old.Selections {
		match := slices.IndexFunc(doc.Selections, func(current DynamicSelection) bool { return current.Key == prior.Key && current.Kind == prior.Kind })
		if match < 0 {
			return review
		}
		next := doc.Selections[match]
		if prior.Alternative != next.Alternative || !slices.Equal(prior.Cells, next.Cells) {
			return review
		}
	}
	return nil
}

// A focused source scan only knows the ancestor chain. Its traversal index
// cannot represent sibling order in an existing destination.
func nextSiblingOrders(d *Destination) map[string]int {
	next := map[string]int{}
	for _, p := range d.Pages {
		next[p.Parent] = max(next[p.Parent], p.Order+1)
	}
	return next
}
func appendNewSiblings(d *Destination, i Intent, materials []Material, docs []Doc) error {
	if i.Auto || d == nil || len(d.Pages) == 0 {
		return nil
	}
	if len(materials) != len(docs) {
		return invalid
	}
	// First reserve the final positions that the author has chosen. A later
	// explicit item must affect an earlier default item in the same batch.
	next := nextSiblingOrders(d)
	fixed := make([]bool, len(docs))
	for j, doc := range docs {
		m := materials[j]
		old := d.Pages[doc.Source]
		legacyPosition := m.Edits == nil && m.Order != 0 && (i.Kind == "book" || len(materials) > 1)
		explicit := slices.Contains(m.Edits, "order") || legacyPosition
		fixed[j] = old != nil || explicit
		if !fixed[j] {
			continue
		}
		order := doc.Order
		if old != nil && old.ManualOrder {
			order = old.Order
		}
		if order < 0 || order >= 1<<30 {
			return review
		}
		if tail, exists := next[doc.Parent]; exists {
			next[doc.Parent] = max(tail, order+1)
		}
	}
	for j, doc := range docs {
		if fixed[j] {
			continue
		}
		order, exists := next[doc.Parent]
		if !exists { // No prior siblings: keep the source traversal.
			continue
		}
		if order < 0 || order >= 1<<30 {
			return review
		}
		docs[j].Order = order
		next[doc.Parent] = order + 1
	}
	return nil
}
