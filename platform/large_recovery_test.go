package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"hash"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// A writer for release-sized download checks. Do not buffer a second full
// response, emit its bytes, or send test data over a network.
type checkingStream struct {
	hash.Hash
	h    http.Header
	code int
}

func (w *checkingStream) Header() http.Header  { return w.h }
func (w *checkingStream) WriteHeader(code int) { w.code = code }

// This test is intentionally opt-in. It can write over 40 GiB of authenticated
// ciphertext. Only accept a dedicated, bounded, temporary test mount.
func TestLargeRecoveryCycle(t *testing.T) {
	root := os.Getenv("LANTERN_TEST_RECOVERY_VOLUME")
	if root == "" {
		t.Skip("explicit disposable recovery volume required")
	}
	base, x := filepath.EvalSymlinks(root)
	must(t, x)
	if (!strings.HasPrefix(base, "/tmp/lantern-") && !strings.HasPrefix(base, "/private/tmp/lantern-")) || filepath.Base(base) != "xlarge" {
		t.Fatal("not a dedicated disposable test path")
	}
	parent, x := os.Stat(filepath.Dir(base))
	must(t, x)
	st, x := os.Stat(base)
	must(t, x)
	if st.Sys().(*syscall.Stat_t).Dev == parent.Sys().(*syscall.Stat_t).Dev || available(base) < 68<<30 || available(base) > 80<<30 || available(filepath.Dir(base)) < 128<<30 {
		t.Fatal("expected a separate empty 72 GiB volume and sufficient host reserve")
	}
	root, x = os.MkdirTemp(base, "recovery-")
	must(t, x)
	defer os.RemoveAll(root)
	e, x := start(Config{Data: root + "/business", Guard: root + "/guard", Backups: root + "/backup", Base: "http://127.0.0.1:8844/"}, true)
	must(t, x)
	defer func() { must(t, e.close()) }()
	owner := author(e)
	started := time.Now()
	d := live(t, e, "manual", "archive")
	replies := publishDocs(t, e, Intent{Target: "new"}, sample("A", "退役标记"), sample("B", "独立读者"))
	stable := replies.pageURL(replies.Pages["B"])
	old := replies.pageURL(replies.Pages["A"])
	const pages = 40
	const perPage = 8
	const total = pages * perPage
	docs := make([]Material, pages)
	keys := make([]string, pages)
	for j := range docs {
		keys[j] = fmt.Sprintf("Chapter%02d", j)
		docs[j] = sample(keys[j], "演练章节"+strconv.Itoa(j))
	}
	d = publishDocs(t, e, Intent{Target: d.ID}, docs...)
	// Distinct sparse inputs model logical volume, not random-source throughput.
	// Every byte still passes the regular object digest, encryption, disk write,
	// decryption and verification. The production bundle has no sparse encoding.
	data := make([]byte, maxFile)
	files := make([]Asset, total)
	initial := available(root)
	for j := range total {
		binary.BigEndian.PutUint64(data, uint64(j+1))
		h := sum(data)
		f, x := os.OpenFile(filepath.Join(e.Data, "objects", h), os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
		must(t, x)
		_, x = f.Write(data[:8])
		must(t, x)
		must(t, f.Truncate(maxFile))
		must(t, f.Close())
		files[j] = Asset{Hash: h, InputHash: h, Size: maxFile, Type: "application/octet-stream", Name: "object-" + strconv.Itoa(j) + ".bin", Download: id()}
	}
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error {
		s.Settings.Keep = 1
		for j, k := range keys {
			p := s.Dest[d.ID].Pages[k]
			p.Assets = files[j*perPage : (j+1)*perPage]
			p.Signature = signature(p.Doc)
		}
		return nil
	}}))
	t.Logf("logicalObjects=%d logicalBytes=%d sparseFixtureAllocation=%d prep=%v", total, uint64(total)*maxFile, initial-available(root), time.Since(started))
	var reads, failed, largest atomic.Uint64
	stop, closed := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(closed)
		timer := time.NewTicker(100 * time.Millisecond)
		defer timer.Stop()
		for {
			select {
			case <-stop:
				return
			case <-timer.C:
			}
			code, body := visit(e, stable)
			if code != 200 || !strings.Contains(body, "独立读者") {
				failed.Add(1)
			} else {
				reads.Add(1)
			}
			if free := available(root); free < initial && initial-free > largest.Load() {
				largest.Store(initial - free)
			}
		}
	}()
	defer func() {
		close(stop)
		<-closed
		t.Logf("unrelated reads=%d errors=%d peakAdditionalVolumeBytes=%d total=%v", reads.Load(), failed.Load(), largest.Load(), time.Since(started))
		if reads.Load() == 0 || failed.Load() != 0 {
			t.Error("unrelated publication interrupted")
		}
	}()
	status(t, e, old, 200, "退役标记", "")
	startPhase := time.Now()
	type backupResult struct {
		b   *Bundle
		err error
	}
	done := make(chan backupResult, 1)
	go func() { b, x := e.backup(); done <- backupResult{b, x} }()
	for {
		paths, _ := filepath.Glob(e.Backups + "/.writing-*")
		if len(paths) > 0 {
			break
		}
		select {
		case <-done:
			t.Fatal("test did not overlap an active local backup")
		case <-time.After(25 * time.Millisecond):
		}
	}
	hit := time.Now()
	result := sendAction(t, e, owner, Request{Action: "withdraw", Source: "A", Terminate: true})
	if result["State"] != "done" {
		t.Fatal("concurrent restriction not verified")
	}
	status(t, e, old, 404, "", "退役标记")
	t.Logf("during copy: in-process author command to refusal=%dms through verification=%v", result["Accepted"].(int64)-hit.UnixMilli(), time.Since(hit))
	out := <-done
	must(t, out.err)
	point := out.b
	file := filepath.Join(e.Backups, point.ID+".lamp")
	info, x := os.Stat(file)
	must(t, x)
	if info.Size() < int64(total)*maxFile || len(e.maintenance.Points) != 1 {
		t.Fatal("incomplete point")
	}
	t.Logf("full backup + authenticated readback + registration + rescan=%v bytes=%d", time.Since(startPhase), info.Size())
	startPhase = time.Now()
	check := make(chan error, 2)
	for range 2 {
		go func() { _, err := e.unpack(file, filepath.Join(e.Guard, "backup.key"), false, false); check <- err }()
	}
	first, second := <-check, <-check
	must(t, first)
	must(t, second)
	t.Logf("two simultaneous independent local decrypt-and-verify readers=%v, streamed by object, no full plaintext copies", time.Since(startPhase))
	startPhase = time.Now()
	review, x := e.maintain(owner, Request{Action: "drill", Backup: point.ID, Target: d.ID})
	must(t, x)
	if len(review.(M)["Rows"].([]string)) < pages {
		t.Fatal("missing review rows")
	}
	t.Logf("read-only full verification and site review=%v", time.Since(startPhase))
	startPhase = time.Now()
	_, x = e.maintain(owner, Request{Action: "restore", ID: id(), Backup: point.ID, Target: d.ID, Confirm: review.(M)["Plan"].(string), Revision: review.(M)["Revision"].(int64), Terminate: true})
	must(t, x)
	if state(e).Dest[d.ID].Status != "stopped" || len(e.maintenance.Points) != 1 || e.maintenance.Points[0].Name == point.ID {
		t.Fatal("prepoint, rotation or hold failed")
	}
	t.Logf("recheck, private object load, replacement safety point, rotation, stop pending reauthorization=%v", time.Since(startPhase))
	startPhase = time.Now()
	d = change(t, e, d, Request{Action: "activate", Selected: keys})
	for _, idx := range []int{0, 137, total - 1} {
		a := d.Pages[keys[idx/perPage]].Assets[idx%perPage]
		w := &checkingStream{Hash: sha256.New(), h: http.Header{}}
		e.ServeHTTP(w, httptest.NewRequest("GET", filePath(d, a, "download"), nil))
		if w.code != 200 || hex.EncodeToString(w.Sum(nil)) != files[idx].Hash {
			t.Fatal("incorrect restored payload")
		}
	}
	status(t, e, old, 404, "", "退役标记")
	status(t, e, stable, 200, "独立读者", "退役标记")
	t.Logf("re-authorize and verify every object, three complete 64 MiB downloads=%v", time.Since(startPhase))
}
