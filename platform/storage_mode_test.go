package main

import (
	"bytes"
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func noBackupConfig(t *testing.T) Config {
	root := t.TempDir()
	cfg := Config{Data: filepath.Join(root, "data"), Guard: filepath.Join(root, "guard"), Gate: filepath.Join(root, "gate"), Base: "http://127.0.0.1:8844/", Small: true, NoBackup: true}
	must(t, os.Mkdir(cfg.Gate, 0700))
	return cfg
}
func absentBackup(t *testing.T, cfg Config) {
	t.Helper()
	for _, p := range []string{filepath.Join(cfg.Guard, "backup.key"), filepath.Join(filepath.Dir(cfg.Data), "backups")} {
		if !missing(p) {
			t.Fatal("created backup material", filepath.Base(p))
		}
	}
	for _, dir := range []string{cfg.Data, cfg.Guard} {
		must(t, filepath.Walk(dir, func(p string, info os.FileInfo, err error) error {
			if err != nil {
				return err
			}
			if strings.HasSuffix(p, ".lamp") || strings.HasPrefix(info.Name(), ".writing-") {
				t.Fatal("backup file created")
			}
			return nil
		}))
	}
}
func volumeContent(t *testing.T, cfg Config) map[string]string {
	t.Helper()
	files := map[string]string{}
	for _, dir := range []string{cfg.Data, cfg.Guard} {
		must(t, filepath.Walk(dir, func(p string, info os.FileInfo, err error) error {
			if err != nil {
				return err
			}
			if !info.IsDir() {
				raw, x := os.ReadFile(p)
				if x != nil {
					return x
				}
				files[p] = sum(raw)
			}
			return nil
		}))
	}
	return files
}
func TestNoBackupLifecycleAndReadOnlyWitness(t *testing.T) {
	c := noBackupConfig(t)
	e, x := start(c, true)
	must(t, x)
	defer func() {
		if !e.closed {
			e.close()
		}
	}()
	if !e.head.NoBackup || e.head.Settings.AutoBackup || e.head.Settings.Keep != 0 || e.report()["Mode"] != "disabled" {
		t.Fatal("wrong initial policy")
	}
	if _, x := verifyVolumes(c, false); x == nil {
		t.Fatal("live service marked stopped")
	}
	before, x := verifyVolumes(c, true)
	must(t, x)
	if before.Claimed || before.Sequence != 0 {
		t.Fatal("unclaimed witness")
	}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, _ int64) error { s.Auth.Login = "synthetic-only"; return nil }}))
	site := live(t, e, "blog", "original")
	d := publishDocs(t, e, Intent{Target: site.ID}, sample("Doc", "immutable selection"))
	p := author(e)
	settings := e.head.Settings
	settings.Name = "changed"
	sendAction(t, e, p, Request{Action: "settings", Settings: settings})
	if e.head.Settings.Name != "changed" {
		t.Fatal("normal settings did not persist")
	}
	for _, action := range []string{"backup", "restore", "drill"} {
		req := Request{ID: "mjob-" + id(), Action: action}
		if _, err := e.submitMaintenance(p, req); err == nil {
			t.Fatal("background maintenance accepted")
		}
		if _, err := e.maintain(p, req); err == nil {
			t.Fatal("foreground maintenance accepted")
		}
	}
	if _, x = e.backup(); x == nil || e.importUnknown("no", "key") == nil || e.checkpoint() == nil {
		t.Fatal("backup or import unexpectedly allowed")
	}
	settings.AutoBackup = true
	if _, err := e.command(p, Request{ID: id(), Action: "settings", Settings: settings}); err == nil {
		t.Fatal("backup setting changed")
	}
	e.scheduled()
	if e.maintenance.Attempt != 0 || len(e.maintenance.Points) != 0 {
		t.Fatal("backup scheduled")
	}
	var tables int
	must(t, e.guard.QueryRow("SELECT count(*) FROM sqlite_master WHERE name IN ('maintenance_jobs','snapshots')").Scan(&tables))
	if tables != 0 {
		t.Fatal("maintenance jobs initialized")
	}
	gate := filepath.Join(c.Gate, "maintenance")
	must(t, os.WriteFile(gate, []byte("maintenance"), 0600))
	if e.write(Change{Action: "test", Apply: noop}) == nil {
		t.Fatal("write while isolated")
	}
	for path, status := range map[string]int{"readyz": 200, "healthz": 200, "api/v1/admin/action": 503, "original/": 503} {
		w := httptest.NewRecorder()
		e.ServeHTTP(w, httptest.NewRequest("GET", c.Base+path, nil))
		if w.Code != status || (path == "readyz" && w.Header().Get("X-Lantern-Backup-Mode") != "disabled") {
			t.Fatalf("bad gate %s %d", path, w.Code)
		}
	}
	prior, x := verifyVolumes(c, true)
	must(t, x)
	if !prior.Claimed || prior.Commit == before.Commit || prior.Install != before.Install {
		t.Fatal("live state proof")
	}
	must(t, e.close())
	if _, err := verifyVolumes(c, true); err == nil {
		t.Fatal("dead instance passed live check")
	}
	fingerprints := volumeContent(t, c)
	final, x := verifyVolumes(c, false)
	must(t, x)
	if *final != *prior || !reflect.DeepEqual(fingerprints, volumeContent(t, c)) {
		t.Fatal("offline inspection wrote or lost data")
	}
	absentBackup(t, c)
	e, x = start(c, false)
	must(t, x)
	if e.head.Dest[d.ID].Pages["Doc"] == nil || e.head.Settings.Name != "changed" {
		t.Fatal("business data lost")
	}
	if e.head.Seq != prior.Sequence || !e.maintenanceClosed() {
		t.Fatal("state changed on restart")
	}
	must(t, os.Remove(gate))
	must(t, e.write(Change{Action: "test", Apply: noop}))
	must(t, e.close())
	absentBackup(t, c)
}

func TestNoBackupRejectsConflictingModesBeforeWrite(t *testing.T) {
	c := noBackupConfig(t)
	e, x := start(c, true)
	must(t, x)
	must(t, e.close())
	prior := volumeContent(t, c)
	bad := c
	bad.NoBackup = false
	bad.Gate = ""
	bad.Backups = filepath.Join(filepath.Dir(c.Data), "backups")
	if _, err := start(bad, false); err == nil || !missing(bad.Backups) {
		t.Fatal("missing mode silently switched")
	}
	if inspectEvidence(bad) == nil {
		t.Fatal("wrong mode accepted")
	}
	if _, err := start(c, true); err == nil || !reflect.DeepEqual(prior, volumeContent(t, c)) {
		t.Fatal("existing state overwritten")
	}
	bad.NoBackup = true
	if _, err := start(bad, false); err == nil {
		t.Fatal("mixed configuration succeeded")
	}
	must(t, os.WriteFile(filepath.Join(c.Guard, modeMarker), []byte("other installation"), 0600))
	prior = volumeContent(t, c)
	if _, err := start(c, false); err == nil || !reflect.DeepEqual(prior, volumeContent(t, c)) {
		t.Fatal("mismatched marker admitted or altered")
	}
	empty := noBackupConfig(t)
	must(t, os.Mkdir(empty.Data, 0700))
	must(t, os.WriteFile(filepath.Join(empty.Data, "owner-data"), []byte("protected"), 0600))
	if _, err := start(empty, true); err == nil || !missing(empty.Guard) {
		t.Fatal("nonempty directory accepted")
	}
	legacy := testEngine(t)
	must(t, legacy.close())
	bad = legacy.Config
	bad.NoBackup = true
	bad.Backups = ""
	prior = volumeContent(t, bad)
	if _, err := start(bad, false); err == nil || !reflect.DeepEqual(prior, volumeContent(t, bad)) {
		t.Fatal("backed installation downgraded")
	}
	original, x := start(legacy.Config, false)
	must(t, x)
	if bytes.Contains(encode(original.head), []byte("NoBackup")) {
		t.Fatal("legacy JSON changed")
	}
	if _, x = original.backup(); x != nil {
		t.Fatal(x)
	}
	must(t, original.close())
}

func TestNoBackupDeniesUnknownOrDirtyState(t *testing.T) {
	c := noBackupConfig(t)
	e, x := start(c, true)
	must(t, x)
	e.release()
	prior := volumeContent(t, c)
	if _, err := start(c, false); err == nil {
		t.Fatal("dirty marker was silently cleared")
	}
	if _, err := verifyVolumes(c, false); err == nil || !reflect.DeepEqual(prior, volumeContent(t, c)) {
		t.Fatal("inspection mutated dirty state")
	}
}
func TestNoBackupConfiguration(t *testing.T) {
	t.Setenv("LANTERN_GATE_DIR", "")
	for _, mode := range []string{"", "off", "false", "DISABLED", "none", " disabled"} {
		t.Setenv("LANTERN_BACKUP_MODE", mode)
		if configureStorage(&Config{}) == nil {
			t.Fatalf("accepted %q", mode)
		}
	}
	t.Setenv("LANTERN_BACKUP_MODE", "enabled")
	t.Setenv("BACKUP_DIR", "")
	if configureStorage(&Config{}) == nil {
		t.Fatal("empty backup path accepted as enabled")
	}
	must(t, os.Unsetenv("LANTERN_BACKUP_MODE"))
	if configureStorage(&Config{}) == nil {
		t.Fatal("missing mode with an empty path silently changed policy")
	}
	must(t, os.Unsetenv("BACKUP_DIR"))
	var legacy Config
	must(t, configureStorage(&legacy))
	if legacy.NoBackup || legacy.Backups != "var/backups" {
		t.Fatal("legacy defaults changed")
	}
	t.Setenv("LANTERN_BACKUP_MODE", "disabled")
	t.Setenv("BACKUP_DIR", "bound")
	if configureStorage(&Config{}) == nil {
		t.Fatal("unexpected backup path")
	}
	t.Setenv("BACKUP_DIR", "")
	var c Config
	must(t, configureStorage(&c))
	if !c.NoBackup || c.Backups != "" {
		t.Fatal("not disabled")
	}
	raw, err := json.Marshal(initial("http://localhost/", "opaque", 0))
	must(t, err)
	if bytes.Contains(raw, []byte("NoBackup")) {
		t.Fatal("old credentials encoding changed")
	}
}

func TestNoBackupRejectsUnknownSchemaAndDamagedObjects(t *testing.T) {
	for _, variant := range []string{"table", "trigger", "version", "object"} {
		t.Run(variant, func(t *testing.T) {
			c := noBackupConfig(t)
			e, x := start(c, true)
			must(t, x)
			if variant == "object" {
				site := live(t, e, "blog", "original")
				publishDocs(t, e, Intent{Target: site.ID}, sample("Doc", "immutable selection"))
				for h := range reachable(e.head, nowMS(), "") {
					must(t, os.WriteFile(filepath.Join(c.Data, "objects", h), []byte("changed"), 0600))
					break
				}
			} else {
				_, x = e.db.Exec(map[string]string{
					"table":   "CREATE TABLE unreviewed(id INTEGER)",
					"trigger": "CREATE TRIGGER migrate BEFORE UPDATE ON current BEGIN SELECT 1; END",
					"version": "PRAGMA user_version=2",
				}[variant])
				must(t, x)
			}
			if _, err := verifyVolumes(c, true); err == nil {
				t.Fatal("live check accepted drift")
			}
			must(t, e.close())
			before := volumeContent(t, c)
			if _, err := start(c, false); err == nil || !reflect.DeepEqual(before, volumeContent(t, c)) {
				t.Fatal("startup accepted or changed original data")
			}
		})
	}
}
