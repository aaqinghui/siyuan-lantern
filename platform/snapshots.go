package main

import (
	"fmt"
	"regexp"
	"strings"
)

type FrozenTable struct {
	Columns  []string
	Rows     [][]string
	Evidence string
}

var tableSlot = regexp.MustCompile(`(?m)^\[\[table:([0-9]+)\]\]$`)

func safeTableText(s string) bool {
	return len(s) <= 1024 && !sourceLeak.MatchString(s) && !strings.ContainsAny(s, "<>\r\n\x00") && !strings.Contains(s, "[[")
}

// Materialize only approved independent cells. The immutable body digest
// includes their text, so two tables cannot share the wrong search document.
func staticTables(body string, tables []FrozenTable) (string, []string, error) {
	matches := tableSlot.FindAllStringSubmatchIndex(body, 65)
	if len(matches) != len(tables) || len(tables) > 64 {
		return "", nil, invalid
	}
	if len(matches) == 0 {
		if strings.Contains(body, "[[table:") {
			return "", nil, invalid
		}
		return body, nil, nil
	}
	var result strings.Builder
	var proofs []string
	writeRow := func(row []string) error {
		result.WriteString("|")
		for _, s := range row {
			if !safeTableText(s) {
				return invalid
			}
			result.WriteString(" ")
			for _, r := range s {
				if strings.ContainsRune("\\|*_`[]#~!&", r) {
					result.WriteByte('\\')
				}
				result.WriteRune(r)
			}
			result.WriteString(" |")
		}
		result.WriteByte('\n')
		return nil
	}
	at := 0
	for i, match := range matches {
		a := tables[i]
		if body[match[2]:match[3]] != fmt.Sprint(i) || len(a.Columns) < 1 || len(a.Columns) > 24 || len(a.Rows) < 1 || len(a.Rows) > 50 || !hashRE.MatchString(a.Evidence) {
			return "", nil, invalid
		}
		result.WriteString(body[at:match[0]])
		at = match[1]
		result.WriteString("\n\n**发布时内容 · 静态表格**\n\n")
		for _, s := range a.Columns {
			if strings.TrimSpace(s) == "" {
				return "", nil, invalid
			}
		}
		if writeRow(a.Columns) != nil {
			return "", nil, invalid
		}
		result.WriteString(strings.Repeat("| --- ", len(a.Columns)) + "|\n")
		for _, row := range a.Rows {
			if len(row) != len(a.Columns) || strings.TrimSpace(strings.Join(row, "")) == "" || writeRow(row) != nil {
				return "", nil, invalid
			}
		}
		result.WriteString("\n")
		proofs = append(proofs, digest(a))
	}
	result.WriteString(body[at:])
	if result.Len() > 2<<20 || strings.Contains(result.String(), "[[table:") {
		return "", nil, invalid
	}
	return result.String(), proofs, nil
}

// Only the selected cell identities (opaque, scoped to one table), their
// approved evidence, and already published alternatives can be replayed.
// Never retain unselected values, a host query, or the raw dynamic expression.
type DynamicSelection struct {
	Key, Kind   string
	Cells       []string `json:",omitempty"`
	Evidence    string   `json:",omitempty"`
	Alternative string   `json:",omitempty"`
}

func validateSelections(m Material) error {
	if len(m.Selections) > 64 {
		return invalid
	}
	seen := map[string]bool{}
	table := 0
	labels := map[string]string{"formula": "公式", "diagram": "图表", "query": "嵌入查询", "other": "扩展内容"}
	for _, sel := range m.Selections {
		if seen[sel.Key] || !hashRE.MatchString(sel.Key) {
			return invalid
		}
		seen[sel.Key] = true
		if sel.Kind == "table" {
			if table >= len(m.Tables) || sel.Alternative != "" || sel.Evidence != m.Tables[table].Evidence || len(sel.Cells) == 0 || len(sel.Cells) > 600 {
				return invalid
			}
			used := map[string]bool{}
			for _, k := range sel.Cells {
				if used[k] || !hashRE.MatchString(k) {
					return invalid
				}
				used[k] = true
			}
			count := 0
			for _, row := range m.Tables[table].Rows {
				for _, cell := range row {
					if strings.TrimSpace(cell) != "" {
						count++
					}
				}
			}
			if count != len(used) {
				return invalid
			}
			table++
		} else {
			label := labels[sel.Kind]
			if label == "" || len(sel.Cells) > 0 || sel.Evidence != "" || strings.TrimSpace(sel.Alternative) == "" || !safeTableText(sel.Alternative) || !strings.Contains(m.Markdown, "〔"+label+" · "+sel.Alternative+"〕") {
				return invalid
			}
		}
	}
	if len(m.Selections) > 0 && table != len(m.Tables) {
		return invalid
	}
	return nil
}
