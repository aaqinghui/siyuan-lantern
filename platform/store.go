package main

import (
	"crypto/subtle"
	"database/sql"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	_ "github.com/mattn/go-sqlite3"
)

type Config struct {
	NoBackup                                                   bool
	Gate                                                       string
	Small                                                      bool
	Data, Guard, Backups, Base, Listen, TLSCert, TLSKey, Proxy string
}
type Barrier struct {
	Kind, Target, Source, Actor, Operation string
	At                                     int64
	admitted                               bool // set only by stop, never by a pending publish
}
type View struct {
	S                   *State
	Stops               map[string]Barrier
	Ticket              uint64
	Reader, RequestRoot string
	AssetSource         string
	Retried             bool
}

func (v View) grantBlocked(actor, target string) bool {
	for _, b := range v.Stops {
		if b.Kind == "grant" && b.Actor == actor && b.Target == target {
			return true
		}
	}
	return false
}
func (v View) blocked(d *Destination, p *Page) bool {
	for _, b := range v.Stops {
		switch b.Kind {
		case "all":
			return true
		case "destination":
			if b.Target == d.ID {
				return true
			}
		case "member":
			if b.Target == d.ID && p != nil && p.Source == b.Source {
				return true
			}
		case "withdraw", "withdrawSync":
			if (b.Kind == "withdraw" || !d.fixed()) && p != nil && p.Source == b.Source {
				return true
			}
		case "fact":
			if !d.fixed() && p != nil && p.under(b.Source) {
				return true
			}
		}
	}
	return false
}

type Engine struct {
	searches   chan struct{}
	corpus     sync.Map
	projection searchIndex
	permitKey  []byte
	Config
	db, guard           *sql.DB
	locks               []*os.File
	writer, gate, files sync.Mutex
	head, logical       *State
	stops               map[string]Barrier
	ticket              uint64
	failed, closed      bool
	clock               func() int64
	lower               int64
	hook                func(string)
	auth                *Sessions
	maintenance         maintenance
}

func nowMS() int64 { return time.Now().UnixMilli() }
func (e *Engine) nowLocked() int64 {
	t := e.clock()
	if t < e.lower {
		e.failed = true
		return 0
	}
	e.lower = t
	return t
}
func (e *Engine) read() (View, int64, error) {
	e.gate.Lock()
	defer e.gate.Unlock()
	n := e.nowLocked()
	if e.failed || e.closed {
		return View{}, 0, locked
	}
	return View{S: e.head, Stops: maps.Clone(e.stops), Ticket: e.ticket}, n, nil
}

// Before handing each segment to HTTP, require the same verified view and live deadline.
func (e *Engine) allow(v View, until int64) bool {
	e.gate.Lock()
	defer e.gate.Unlock()
	t := e.nowLocked()
	if e.failed || e.closed || e.maintenanceClosed() || until != 0 && t >= until {
		return false
	}
	if v.Ticket == e.ticket {
		return true
	}
	// Public responses may outlive an unrelated commit. Never extend the
	// same exception to author or device responses, nor to a recovered view.
	if v.Reader == "" || v.S.Recovery != e.head.Recovery {
		return false
	}
	old, next := v.S.Dest[v.Reader], e.head.Dest[v.Reader]
	if old == nil || next == nil || !next.active(t) || next.Revision != old.Revision || next.Epoch != old.Epoch || next.Recovery != old.Recovery || next.Session != old.Session || next.URL != old.URL {
		return false
	}
	for k, b := range e.stops {
		if _, seen := v.Stops[k]; seen {
			continue
		}
		switch b.Kind {
		case "all":
			return false
		case "destination", "member":
			if b.Target == v.Reader {
				return false
			}
		case "withdraw", "withdrawSync":
			if (b.Kind == "withdraw" || !next.fixed()) && next.Pages[b.Source] != nil {
				return false
			}
		case "fact":
			if !next.fixed() {
				// A media segment licensed solely by this page is independent of
				// restrictions on unrelated trees. Keep the conservative fallback for
				// media on pages with dependencies, and for entire rendered responses.
				a := next.Pages[v.AssetSource]
				if a == nil || len(a.Refs) != 0 || a.under(b.Source) {
					return false
				}
			}
		}
	}
	return true
}
func (e *Engine) stop(b Barrier, check func(*State, int64) error) (string, error) {
	e.gate.Lock()
	defer e.gate.Unlock()
	t := e.nowLocked()
	// Admission and readiness share this lock. Once the gate is visible,
	// reject before installing a barrier. Already admitted restrictions drain.
	if e.closed || e.failed || e.maintenanceClosed() {
		return "", locked
	}
	if err := check(e.logical, t); err != nil {
		return "", err
	}
	b.At = t
	b.admitted = true
	k := id()
	e.stops[k] = b
	e.ticket++
	return k, nil
}
func (e *Engine) phase(p string) {
	if e.hook != nil {
		e.hook(p)
	}
}
func (e *Engine) fail() error { e.gate.Lock(); e.failed = true; e.gate.Unlock(); return locked }

type Change struct {
	Actor, Op, Action, Target, Stop string
	finishWithdrawal                bool
	Apply                           func(*State, int64) error
	Final                           func(*State, int64, map[string]Barrier) error
}
type decision struct {
	Seq, At, Accepted                                                        int64
	Commit, Previous, Installation, Operation, Target, Action, Outcome, Hash string
}

// One durable writer. R and the final authorization of readers never wait for disk.
func (e *Engine) write(c Change) error {
	e.writer.Lock()
	defer e.writer.Unlock()
	v, t, err := e.read()
	if err != nil {
		return err
	}
	if c.Stop != "" {
		// Only the original in-memory admission may finish across the gate.
		// The normal permission, version and final checks still run below.
		b, ok := v.Stops[c.Stop]
		if !ok || !b.admitted || b.Operation != "" && b.Operation != c.Op {
			return locked
		}
	} else if e.maintenanceClosed() {
		o := v.S.Ops[key(c.Actor, c.Op)]
		if !c.finishWithdrawal || c.Action != "verify" || o == nil || o.Action != "withdraw" || o.State != "checking" {
			return locked
		}
	}
	s := copyState(v.S)
	if err = c.Apply(s, t); err != nil {
		if c.Stop != "" {
			e.finishStop(c.Stop)
		}
		return err
	}
	if err = s.valid(); err != nil || s.NoBackup != e.NoBackup {
		return e.fail()
	}
	d := decision{Seq: s.Seq + 1, At: t, Commit: id(), Previous: s.Commit, Installation: s.Install, Operation: sum([]byte(key(c.Actor, c.Op))), Target: c.Target, Action: c.Action, Outcome: "accepted", Accepted: v.Stops[c.Stop].At}
	e.phase("intent")
	if _, err = e.guard.Exec("UPDATE marker SET pending=?,stage='write'", encode(d)); err != nil {
		return e.fail()
	}
	if _, err = e.db.Exec("INSERT OR REPLACE INTO pending(id,proposal) VALUES(1,?)", encode(s)); err != nil {
		return e.fail()
	}
	if _, err = e.guard.Exec("UPDATE marker SET stage='decide'"); err != nil {
		return e.fail()
	}
	e.phase("G")
	e.gate.Lock()
	d.At = e.nowLocked()
	if e.failed || e.closed {
		e.gate.Unlock()
		return locked
	}
	if c.Final != nil {
		err = c.Final(s, d.At, e.stops)
	}
	if err != nil {
		d.Outcome = "rejected"
		e.gate.Unlock()
		s = copyState(v.S)
		e.gate.Lock()
		if c.Action == "commit" {
			if op := s.Ops[key(c.Actor, c.Op)]; op != nil && op.State == "review" {
				op.State = "conflict"
				op.Docs = nil
				op.Confirm = ""
			}
		}
	} else {
		e.logical = s
	}
	s.Seq = d.Seq
	s.Commit = d.Commit
	s.Time = d.At
	e.logical = s
	// A decision restricting a destination cannot serve its older representation while P is pending.
	if c.Target != "" && err == nil && c.Action != "stage" && c.Action != "begin" && c.Action != "cancel" && c.Action != "sync" && c.Action != "grant" {
		e.stops[d.Commit] = Barrier{Kind: "destination", Target: c.Target, At: d.At}
		e.ticket++
	}
	e.gate.Unlock()
	e.phase("V")
	raw := encode(s)
	d.Hash = sum(raw)
	tx, x := e.db.Begin()
	if x != nil {
		return e.fail()
	}
	defer tx.Rollback()
	if _, x = tx.Exec("UPDATE current SET data=?,seq=?,stamp=?", raw, d.Seq, d.Commit); x != nil {
		return e.fail()
	}
	if _, x = tx.Exec("DELETE FROM pending"); x != nil || tx.Commit() != nil {
		return e.fail()
	}
	g, x := e.guard.Begin()
	if x != nil {
		return e.fail()
	}
	defer g.Rollback()
	if _, x = g.Exec("INSERT INTO decisions(seq,stamp,data) VALUES(?,?,?)", d.Seq, d.Commit, encode(d)); x != nil {
		return e.fail()
	}
	if _, x = g.Exec("UPDATE marker SET seq=?, stamp=?, floor=?, pending=NULL, stage='ready'", d.Seq, d.Commit, d.At); x != nil {
		return e.fail()
	}
	e.phase("witness")
	if g.Commit() != nil || !e.proven(d.Seq, d.Commit, d.Hash) {
		return e.fail()
	}
	e.phase("P")
	e.gate.Lock()
	e.head = s
	e.ticket++
	delete(e.stops, c.Stop)
	delete(e.stops, d.Commit)
	e.gate.Unlock()
	return err
}
func (e *Engine) finishStop(k string) {
	e.gate.Lock()
	defer e.gate.Unlock()
	delete(e.stops, k)
	e.ticket++
}
func (e *Engine) proven(seq int64, stamp, hash string) bool {
	var b []byte
	var d decision
	return e.guard.QueryRow("SELECT data FROM decisions WHERE seq=? AND stamp=?", seq, stamp).Scan(&b) == nil && json.Unmarshal(b, &d) == nil && d.Seq == seq && d.Commit == stamp && subtle.ConstantTimeCompare([]byte(d.Hash), []byte(hash)) == 1
}
func openDB(path string) (*sql.DB, error) {
	db, err := sql.Open("sqlite3", "file:"+filepath.ToSlash(path)+"?_journal_mode=WAL&_synchronous=FULL&_foreign_keys=on&_busy_timeout=3000&_secure_delete=on")
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	var status string
	var fk, sync int
	if db.QueryRow("pragma integrity_check").Scan(&status) != nil || status != "ok" || db.QueryRow("pragma foreign_keys").Scan(&fk) != nil || fk != 1 || db.QueryRow("pragma synchronous").Scan(&sync) != nil || sync != 2 {
		db.Close()
		return nil, locked
	}
	return db, nil
}
func start(cfg Config, init bool) (eng *Engine, err error) {
	if err = cfg.validateStorage(init); err != nil {
		return nil, err
	}
	if cfg.NoBackup && !init {
		if _, err = verifyVolumes(cfg, false); err != nil {
			return nil, storageMismatch
		}
	}
	e := &Engine{searches: make(chan struct{}, 12), permitKey: randBytes(32), Config: cfg, clock: nowMS, stops: map[string]Barrier{}, auth: newSessions()}
	defer func() {
		if err != nil {
			e.release()
		}
	}()
	if cfg.Small {
		e.searches = make(chan struct{}, 2)
		e.auth.small = true
		e.auth.authors = make(chan struct{}, 1)
		e.auth.readers = make(chan struct{}, 1)
		e.auth.waiting = make(chan struct{}, 2)
		e.projection.limit = 24 << 20
	}
	directories := map[string]bool{}
	dirs := []string{cfg.Data, cfg.Guard}
	if !cfg.NoBackup {
		dirs = append(dirs, cfg.Backups)
	}
	for _, p := range dirs {
		if p == "" {
			return nil, invalid
		}
		if err = os.MkdirAll(p, 0700); err != nil {
			return nil, err
		}
		abs, _ := filepath.Abs(p)
		real, x := filepath.EvalSymlinks(abs)
		if x != nil || directories[real] {
			return nil, invalid
		}
		directories[real] = true
		f, x := os.OpenFile(filepath.Join(p, ".lock"), os.O_CREATE|os.O_RDWR, 0600)
		if x != nil {
			return nil, x
		}
		e.locks = append(e.locks, f)
		if syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
			return nil, errors.New("已有实例占用持久卷")
		}
	}
	if cfg.NoBackup && init {
		for _, p := range dirs {
			files, x := os.ReadDir(p)
			if x != nil || len(files) != 1 || files[0].Name() != ".lock" || !files[0].Type().IsRegular() {
				return nil, storageMismatch
			}
		}
	}
	if err = os.MkdirAll(filepath.Join(cfg.Data, "objects"), 0700); err != nil {
		return nil, err
	}
	a, b := filepath.Join(cfg.Data, "platform.db"), filepath.Join(cfg.Guard, "journal.db")
	for _, path := range []string{a, b} {
		_, x := os.Stat(path)
		if init && !os.IsNotExist(x) || !init && x != nil {
			return nil, errors.New("卷与初始化方式不符，已阻止自动重建")
		}
	}
	if e.db, err = openDB(a); err != nil {
		return nil, err
	}
	if e.guard, err = openDB(b); err != nil {
		return nil, err
	}
	if init {
		base, x := canonical(cfg.Base)
		if x != nil || rootOf(base) != base {
			return nil, invalid
		}
		claim := id()
		s := initial(base, claim, nowMS())
		if cfg.NoBackup {
			s.NoBackup = true
			s.Settings.AutoBackup = false
			s.Settings.Keep = 0
		}
		raw := encode(s)
		if _, err = e.db.Exec(dataSchema+"; INSERT INTO current VALUES(0,?,?)", s.Commit, raw); err != nil {
			return nil, err
		}
		d := decision{Installation: s.Install, Commit: s.Commit, At: s.Time, Outcome: "init", Hash: sum(raw)}
		schema := guardSchema
		if !cfg.NoBackup {
			schema = "CREATE TABLE snapshots(id TEXT PRIMARY KEY,seq INTEGER,stamp TEXT,manifest TEXT); " + schema
		}
		if _, err = e.guard.Exec(schema+"; INSERT INTO marker VALUES(0,?,?,1,'ready',NULL); INSERT INTO decisions VALUES(0,?,?)", s.Commit, s.Time, s.Commit, encode(d)); err != nil {
			return nil, err
		}
		if err = privateFile(cfg.Guard, "claim", []byte(claim)); err != nil {
			return nil, err
		}
		if cfg.NoBackup {
			err = privateFile(cfg.Guard, modeMarker, markerFor(s.Install))
		} else {
			err = privateFile(cfg.Guard, "backup.key", randBytes(32))
		}
		if err != nil {
			return nil, err
		}
	}
	var raw []byte
	var seq int64
	var stamp string
	if e.guard.QueryRow("SELECT seq,stamp,floor FROM marker WHERE clean=1 AND pending IS NULL AND stage='ready'").Scan(&seq, &stamp, &e.lower) != nil || nowMS() < e.lower || e.db.QueryRow("SELECT data FROM current WHERE seq=? AND stamp=? AND NOT EXISTS(SELECT 1 FROM pending)", seq, stamp).Scan(&raw) != nil || !e.proven(seq, stamp, sum(raw)) {
		return nil, errors.New("停机、时钟或独立裁决无法核实，保持隔离，请恢复到新卷")
	}
	var s State
	if json.Unmarshal(raw, &s) != nil || s.valid() != nil || s.Seq != seq || s.Commit != stamp {
		return nil, locked
	}
	if err = cfg.matchInstallation(&s); err != nil {
		return nil, err
	}
	if base, x := canonical(cfg.Base); x != nil || s.Settings.Base != base {
		return nil, errors.New("外部管理地址和安装记录不一致")
	}
	if err = e.checkJournal(&s); err != nil {
		return nil, err
	}
	if !cfg.NoBackup {
		if err = e.openJobs(); err != nil {
			return nil, err
		}
	}
	if _, err = e.guard.Exec("UPDATE marker SET clean=0"); err != nil {
		return nil, err
	}
	if !cfg.NoBackup && available(cfg.Data) > 1024<<20 {
		e.projection.open(cfg.Data)
	}
	e.head = &s
	e.logical = &s
	return e, nil
}
func (e *Engine) release() {
	e.projection.close()
	if e.db != nil {
		e.db.Close()
	}
	if e.guard != nil {
		e.guard.Close()
	}
	for _, f := range e.locks {
		f.Close()
	}
}

// Withdrawal has a durable second step. Between the removal and verification
// commits the page is already hidden, but the installation is not drained.
func pendingWithdrawal(s *State) bool {
	for _, o := range s.Ops {
		if o != nil && o.Action == "withdraw" && o.State == "checking" {
			return true
		}
	}
	return false
}

// Called only with writer held. Do not hold gate across disk reads: an
// authorized restriction must never queue behind a database operation.
func (e *Engine) settledOnDisk(s *State) bool {
	var marker, current int
	return e.guard.QueryRow("SELECT count(*) FROM marker WHERE seq=? AND stamp=? AND clean=0 AND pending IS NULL AND stage='ready'", s.Seq, s.Commit).Scan(&marker) == nil && marker == 1 &&
		e.db.QueryRow("SELECT count(*) FROM current WHERE seq=? AND stamp=? AND NOT EXISTS(SELECT 1 FROM pending)", s.Seq, s.Commit).Scan(&current) == nil && current == 1
}

func (e *Engine) readyForSwitch(view View) bool {
	if !e.writer.TryLock() {
		return false
	}
	defer e.writer.Unlock()
	if pendingWithdrawal(view.S) || !e.settledOnDisk(view.S) {
		return false
	}
	e.gate.Lock()
	defer e.gate.Unlock()
	return !e.closed && !e.failed && e.head == view.S && e.logical == e.head && len(e.stops) == 0
}

func (e *Engine) close() error {
	e.maintenance.job.Lock()
	defer e.maintenance.job.Unlock()
	// HTTP shutdown drains requests first. A premature switch must not
	// close a queued restriction out of its writer or clear the dirty flag.
	if e.NoBackup {
		if !e.writer.TryLock() {
			return locked
		}
	} else {
		e.writer.Lock()
	}
	defer e.writer.Unlock()
	settled := e.settledOnDisk(e.head)
	e.gate.Lock()
	defer e.gate.Unlock()
	if e.NoBackup && !e.failed && (len(e.stops) != 0 || e.logical != e.head || pendingWithdrawal(e.head)) {
		return locked
	}
	defer e.release()
	e.closed = true
	if e.NoBackup {
		e.nowLocked()
	}
	if !settled || e.failed || len(e.stops) > 0 || e.logical != e.head || !e.proven(e.head.Seq, e.head.Commit, digest(e.head)) {
		return locked
	}
	result, err := e.guard.Exec("UPDATE marker SET clean=1,floor=? WHERE stage='ready' AND pending IS NULL AND clean=0 AND seq=? AND stamp=?", e.lower, e.head.Seq, e.head.Commit)
	if err != nil {
		return err
	}
	if count, x := result.RowsAffected(); x != nil || count != 1 {
		return locked
	}
	return nil
}
func privateFile(dir, name string, data []byte) error {
	f, err := os.CreateTemp(dir, ".stage-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if _, err = f.Write(data); err != nil {
		return err
	}
	if err = f.Sync(); err != nil {
		return err
	}
	if err = f.Close(); err != nil {
		return err
	}
	if err = os.Rename(f.Name(), filepath.Join(dir, name)); err != nil {
		return err
	}
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}
