package main

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"path/filepath"
	"time"
)

func (e *Engine) registered(b *Bundle) bool {
	var hash string
	return e.guard.QueryRow("SELECT manifest FROM snapshots WHERE id=? AND seq=? AND stamp=?", b.ID, b.Snapshot.Seq, b.Stamp).Scan(&hash) == nil && same(hash, digest(b))
}
func (e *Engine) checkJournal(s *State) error {
	return e.checkJournalAt(s, nil)
}
func (e *Engine) checkJournalAt(s *State, anchor *DecisionWitness) error {
	rows, err := e.guard.Query("SELECT seq,stamp,data FROM decisions ORDER BY seq")
	if err != nil {
		return locked
	}
	defer rows.Close()
	var expected int64
	var previous string
	var lower int64
	for rows.Next() {
		var d decision
		var raw []byte
		var stamp string
		var seq int64
		if rows.Scan(&seq, &stamp, &raw) != nil || json.Unmarshal(raw, &d) != nil || seq != expected || d.Seq != expected || d.Installation != s.Install || d.Previous != previous || d.Commit != stamp || d.At < lower || !hashRE.MatchString(d.Hash) {
			return locked
		}
		if anchor != nil && seq == anchor.Sequence {
			anchor.Hash = d.Hash
		}
		expected++
		previous = d.Commit
		lower = d.At
	}
	if rows.Err() != nil || expected != s.Seq+1 || previous != s.Commit || s.Time != lower {
		return locked
	}
	return nil
}

// Offline diagnosis deliberately never clears a dirty marker. Even equal
// counters cannot exclude an in-memory withdrawal immediately before a crash.
func inspectEvidence(cfg Config) error {
	if cfg.NoBackup {
		return printVolumeProof(cfg, false, 0)
	}
	if cfg.validateStorage(false) != nil {
		return storageMismatch
	}
	open := func(path string) (*sql.DB, error) {
		return sql.Open("sqlite3", "file:"+filepath.ToSlash(path)+"?mode=ro&_query_only=on")
	}
	g, x := open(filepath.Join(cfg.Guard, "journal.db"))
	if x != nil {
		return x
	}
	defer g.Close()
	db, x := open(filepath.Join(cfg.Data, "platform.db"))
	if x != nil {
		return x
	}
	defer db.Close()
	var clean int
	var stamp, stage string
	var seq int64
	if g.QueryRow("select seq,stamp,clean,stage from marker").Scan(&seq, &stamp, &clean, &stage) != nil {
		return locked
	}
	fmt.Printf("独立记录序号 %d，干净停机 %t，待决 %t\n", seq, clean == 1, stage != "ready")
	var raw []byte
	var s State
	e := Engine{guard: g}
	if db.QueryRow("select data from current where seq=? and stamp=?", seq, stamp).Scan(&raw) != nil || json.Unmarshal(raw, &s) != nil || s.valid() != nil || s.Seq != seq || s.Commit != stamp || e.checkJournal(&s) != nil || !e.proven(seq, stamp, sum(raw)) {
		return locked
	}
	fmt.Printf("两卷最后可核提交一致，UTC 时间 %s，操作记录 %d 条。此检查不授权重新开放。\n", time.UnixMilli(s.Time).UTC().Format(time.RFC3339Nano), len(s.Ops))
	if clean != 1 || stage != "ready" {
		return locked
	}
	return nil
}
