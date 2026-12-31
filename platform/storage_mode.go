package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

const dataSchema = "CREATE TABLE current(seq INTEGER PRIMARY KEY,stamp TEXT UNIQUE,data BLOB NOT NULL); CREATE TABLE pending(id INTEGER PRIMARY KEY,proposal BLOB NOT NULL)"
const guardSchema = "CREATE TABLE marker(seq INTEGER,stamp TEXT,floor INTEGER,clean INTEGER,stage TEXT,pending BLOB); CREATE TABLE decisions(seq INTEGER PRIMARY KEY,stamp TEXT UNIQUE,data BLOB)"

const disabledMode = "disabled"
const storageABI = "original-volumes-v1"
const modeMarker = "storage.mode"

var storageMismatch = errors.New("存储策略或安装记录不匹配，已拒绝启动。请核对原卷，不要重新初始化")

func (c Config) mode() string {
	if c.NoBackup {
		return disabledMode
	}
	return "enabled"
}

func configureStorage(c *Config) error {
	mode, provided := os.LookupEnv("LANTERN_BACKUP_MODE")
	if !provided {
		mode = "enabled" // R9 and older installations.
	}
	c.Gate = os.Getenv("LANTERN_GATE_DIR")
	switch mode {
	case "enabled":
		path, explicit := os.LookupEnv("BACKUP_DIR")
		if c.Gate != "" || (explicit && path == "") {
			return storageMismatch
		}
		c.Backups = env("BACKUP_DIR", "var/backups")
	case disabledMode:
		if os.Getenv("BACKUP_DIR") != "" {
			return storageMismatch
		}
		c.NoBackup = true
		c.Backups = ""
	default:
		return storageMismatch
	}
	return nil
}

// This marker is only an installation binding. It contains no secret, state
// snapshot or user data. The independent data row also pins the same policy.
func markerFor(install string) []byte {
	return []byte(storageABI + " " + sum([]byte(install)) + "\n")
}
func regular(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info.Mode().IsRegular()
}
func missing(path string) bool {
	_, err := os.Lstat(path)
	return os.IsNotExist(err)
}
func (c Config) validateStorage(init bool) error {
	if c.Data == "" || c.Guard == "" || c.NoBackup != (c.Backups == "") {
		return storageMismatch
	}
	key := filepath.Join(c.Guard, "backup.key")
	binding := filepath.Join(c.Guard, modeMarker)
	if !c.NoBackup {
		if !missing(binding) || (!init && !regular(key)) {
			return storageMismatch
		}
		return nil
	}
	if !missing(key) || (!init && !regular(binding)) {
		return storageMismatch
	}
	// A new unbacked installation must start with empty, disjoint volumes.
	paths := []string{c.Data, c.Guard}
	if c.Gate != "" {
		paths = append(paths, c.Gate)
	}
	var dirs []string
	for i, p := range paths {
		abs, x := filepath.Abs(p)
		if x != nil {
			return storageMismatch
		}
		real, x := filepath.EvalSymlinks(abs)
		if x != nil {
			if !init || i == 2 || !os.IsNotExist(x) || !missing(abs) {
				return storageMismatch
			}
			ancestor := filepath.Dir(abs)
			for missing(ancestor) {
				ancestor = filepath.Dir(ancestor)
			}
			resolved, x := filepath.EvalSymlinks(ancestor)
			suffix, y := filepath.Rel(ancestor, abs)
			if x != nil || y != nil {
				return storageMismatch
			}
			real = filepath.Join(resolved, suffix)
		} else {
			info, x := os.Lstat(abs)
			if x != nil || !info.IsDir() {
				return storageMismatch
			}
			if init && i < 2 {
				contents, x := os.ReadDir(abs)
				if x != nil || len(contents) != 0 {
					return storageMismatch
				}
			}
		}
		for _, other := range dirs {
			left, x := filepath.Rel(other, real)
			right, y := filepath.Rel(real, other)
			if x != nil || y != nil || filepath.IsLocal(left) || filepath.IsLocal(right) {
				return storageMismatch
			}
		}
		dirs = append(dirs, real)
	}
	if !init {
		if !regular(filepath.Join(c.Data, "platform.db")) || !regular(filepath.Join(c.Guard, "journal.db")) {
			return storageMismatch
		}
	}
	return nil
}
func (c Config) matchInstallation(s *State) error {
	if c.NoBackup != s.NoBackup {
		return storageMismatch
	}
	if c.NoBackup {
		buf, err := os.ReadFile(filepath.Join(c.Guard, modeMarker))
		if err != nil || string(buf) != string(markerFor(s.Install)) || s.Settings.AutoBackup || s.Settings.Keep != 0 {
			return storageMismatch
		}
	}
	return nil
}

func (c Config) maintenanceClosed() bool {
	if !c.NoBackup || c.Gate == "" {
		return false
	}
	d, err := os.Lstat(c.Gate)
	return err != nil || !d.IsDir() || !missing(filepath.Join(c.Gate, "maintenance"))
}

// Only authenticated release tooling uses this machine-readable witness.
// It is deliberately insufficient to reconstruct a database or roll data back.
type DecisionWitness struct {
	Sequence int64
	Hash     string
}

type VolumeProof struct {
	Policy, ABI, Contract, Install, Commit string
	Format                                 int
	Sequence                               int64
	Claimed                                bool
	Anchor                                 *DecisionWitness `json:"Anchor,omitempty"`
}

func readOnlyDB(path string, live bool) (*sql.DB, error) {
	if !regular(path) || !missing(path+"-journal") {
		return nil, locked
	}
	full, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	u := url.URL{Scheme: "file", Path: filepath.ToSlash(full)}
	u.RawQuery = "mode=ro&_query_only=on&_busy_timeout=1000"
	if live {
		// Never ignore a live WAL. A read-only mount must already have both files.
		if !regular(path+"-wal") || !regular(path+"-shm") {
			return nil, locked
		}
	} else {
		if !missing(path + "-wal") {
			info, x := os.Lstat(path + "-wal")
			if x != nil || !info.Mode().IsRegular() || info.Size() != 0 {
				return nil, locked
			}
		}
		// The stopped writer's locks are held and there is no uncheckpointed WAL.
		u.RawQuery += "&immutable=1"
	}
	db, x := sql.Open("sqlite3", u.String())
	if x != nil {
		return nil, x
	}
	db.SetMaxOpenConns(1)
	var ok string
	var ro int
	if db.QueryRow("PRAGMA query_only").Scan(&ro) != nil || ro != 1 ||
		db.QueryRow("PRAGMA quick_check").Scan(&ok) != nil || ok != "ok" {
		db.Close()
		return nil, locked
	}
	return db, nil
}

// Pin user-defined DDL, including all indexes and triggers. Refuse schema
// changes before a writer starts, even if the logical version did not change.
func exactSchema(db *sql.DB, ddl string) bool {
	var v, app int
	if db.QueryRow("PRAGMA user_version").Scan(&v) != nil || v != 0 ||
		db.QueryRow("PRAGMA application_id").Scan(&app) != nil || app != 0 {
		return false
	}
	rows, err := db.Query("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY rowid")
	if err != nil {
		return false
	}
	defer rows.Close()
	var stmts []string
	for rows.Next() {
		var sql string
		if rows.Scan(&sql) != nil {
			return false
		}
		stmts = append(stmts, sql)
	}
	return rows.Err() == nil && strings.Join(stmts, "; ") == ddl
}

func verifyVolumes(cfg Config, live bool) (*VolumeProof, error) {
	return verifyVolumesAt(cfg, live, 0)
}

func verifyVolumesAt(cfg Config, live bool, expected int64) (*VolumeProof, error) {
	if expected < 0 {
		return nil, storageMismatch
	}
	var anchor *DecisionWitness
	if expected > 0 {
		anchor = &DecisionWitness{Sequence: expected}
	}
	if !cfg.NoBackup || cfg.validateStorage(false) != nil {
		return nil, storageMismatch
	}
	for _, dir := range []string{cfg.Data, cfg.Guard} {
		path := filepath.Join(dir, ".lock")
		if !regular(path) {
			return nil, locked
		}
		f, x := os.Open(path)
		if x != nil {
			return nil, locked
		}
		defer f.Close()
		err := syscall.Flock(int(f.Fd()), syscall.LOCK_SH|syscall.LOCK_NB)
		if live && !errors.Is(err, syscall.EWOULDBLOCK) || !live && err != nil {
			return nil, locked
		}
	}
	guard, x := readOnlyDB(filepath.Join(cfg.Guard, "journal.db"), live)
	if x != nil {
		return nil, x
	}
	defer guard.Close()
	db, x := readOnlyDB(filepath.Join(cfg.Data, "platform.db"), live)
	if x != nil {
		return nil, x
	}
	defer db.Close()
	if !exactSchema(db, dataSchema) || !exactSchema(guard, guardSchema) {
		return nil, locked
	}
	var seq, floor int64
	var stamp string
	clean := 1
	if live {
		clean = 0
	}
	q := "SELECT seq,stamp,floor FROM marker WHERE clean=? AND stage='ready' AND pending IS NULL AND (SELECT count(*) FROM marker)=1"
	if guard.QueryRow(q, clean).Scan(&seq, &stamp, &floor) != nil || floor > nowMS() {
		return nil, locked
	}
	var raw []byte
	var s State
	e := Engine{Config: cfg, guard: guard}
	if db.QueryRow("SELECT data FROM current WHERE seq=? AND stamp=? AND NOT EXISTS(SELECT 1 FROM pending) AND (SELECT count(*) FROM current)=1", seq, stamp).Scan(&raw) != nil ||
		json.Unmarshal(raw, &s) != nil || s.valid() != nil || pendingWithdrawal(&s) || s.Seq != seq || s.Commit != stamp || cfg.matchInstallation(&s) != nil || e.checkJournalAt(&s, anchor) != nil || !e.proven(seq, stamp, sum(raw)) || digest(&s) != sum(raw) {
		return nil, locked
	}
	base, err := canonical(cfg.Base)
	if err != nil || base != s.Settings.Base {
		return nil, locked
	}
	objects, err := os.Lstat(filepath.Join(cfg.Data, "objects"))
	if err != nil || !objects.IsDir() {
		return nil, locked
	}
	buf := make([]byte, assetSegment)
	for h := range reachable(&s, nowMS(), "") {
		if !e.intactObject(h, buf, nil) {
			return nil, locked
		}
	}
	var seq2, floor2 int64
	var stamp2 string
	if guard.QueryRow(q, clean).Scan(&seq2, &stamp2, &floor2) != nil || seq2 != seq || stamp2 != stamp || floor2 != floor {
		return nil, locked
	}
	// Report a shorter authenticated head with an empty requested hash.
	// The controller must distinguish a rewind from an unavailable verifier.
	if anchor != nil && expected <= seq && !hashRE.MatchString(anchor.Hash) {
		return nil, locked
	}
	return &VolumeProof{cfg.mode(), storageABI, publicationContract, sum([]byte(s.Install)), sum(raw), s.Version, seq, s.Auth.Login != "", anchor}, nil
}
func printVolumeProof(cfg Config, live bool, expected int64) error {
	p, x := verifyVolumesAt(cfg, live, expected)
	if x != nil {
		return x
	}
	fmt.Println(string(encode(p)))
	return nil
}
