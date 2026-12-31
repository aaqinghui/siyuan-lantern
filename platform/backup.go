package main

import (
	"crypto/aes"
	"crypto/cipher"
	"encoding/binary"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"
)

type Point struct {
	Name    string
	At, Seq int64
	Objects int
	Bytes   int64
}
type maintenance struct {
	sync.Mutex
	job                   sync.Mutex
	Attempt, Valid, Drill int64
	Error                 string
	Points                []Point
	Checking              bool
	latest                MaintenanceJob
	details               M
	generation, recovery  int64
}
type Bundle struct {
	Format           int
	ID, Proof, Stamp string
	At               int64
	Snapshot         *State
	Objects          []string
}

func (e *Engine) report() M {
	if e.NoBackup {
		return M{"Mode": disabledMode, "Free": available(e.Data)}
	}
	a := &e.maintenance
	a.Lock()
	defer a.Unlock()
	return M{"Mode": e.mode(), "Job": a.latest, "Checking": a.Checking, "Attempt": a.Attempt, "Valid": a.Valid, "Drill": a.Drill, "Error": a.Error, "Points": slices.Clone(a.Points), "Free": available(e.Data), "BackupFree": available(e.Backups)}
}
func cipherFor(path string) (cipher.AEAD, error) {
	key, x := os.ReadFile(path)
	if x != nil || len(key) != 32 {
		return nil, invalid
	}
	block, x := aes.NewCipher(key)
	if x != nil {
		return nil, x
	}
	return cipher.NewGCMWithRandomNonce(block)
}
func writePart(w io.Writer, c cipher.AEAD, b []byte, name string) error {
	data := c.Seal(nil, nil, b, []byte(name))
	if x := binary.Write(w, binary.BigEndian, uint64(len(data))); x != nil {
		return x
	}
	_, x := w.Write(data)
	return x
}
func readPart(r io.Reader, c cipher.AEAD, name string) ([]byte, error) {
	var n uint64
	if binary.Read(r, binary.BigEndian, &n) != nil || n > 128<<20 || n < uint64(c.Overhead()) {
		return nil, invalid
	}
	b := make([]byte, n)
	if _, x := io.ReadFull(r, b); x != nil {
		return nil, invalid
	}
	return c.Open(nil, nil, b, []byte(name))
}
func (e *Engine) unpack(path, keyfile string, unknown, load bool) (*Bundle, error) {
	if e.NoBackup {
		return nil, denied
	}
	stat, x := os.Lstat(path)
	if x != nil || !stat.Mode().IsRegular() {
		return nil, invalid
	}
	f, x := os.Open(path)
	if x != nil {
		return nil, x
	}
	defer f.Close()
	c, x := cipherFor(keyfile)
	if x != nil {
		return nil, x
	}
	raw, x := readPart(f, c, "lantern/full/1")
	if x != nil {
		return nil, invalid
	}
	var b Bundle
	if json.Unmarshal(raw, &b) != nil || b.Snapshot == nil || b.Format != 1 || b.Snapshot.valid() != nil || b.Stamp != b.Snapshot.Commit {
		return nil, invalid
	}
	if !unknown && (!e.proven(b.Snapshot.Seq, b.Stamp, b.Proof) || !e.registered(&b)) {
		return nil, invalid
	}
	needed := reachable(b.Snapshot, b.At, "")
	for _, h := range b.Objects {
		if !needed[h] || !hashRE.MatchString(h) {
			return nil, invalid
		}
		bytes, x := readPart(f, c, b.ID+"/"+h)
		if x != nil || sum(bytes) != h {
			return nil, invalid
		}
		if load {
			if _, x = e.saveObject(bytes); x != nil {
				return nil, x
			}
		}
		delete(needed, h)
	}
	var tail [1]byte
	if n, x := f.Read(tail[:]); len(needed) > 0 || n != 0 || x != io.EOF {
		return nil, invalid
	}
	return &b, nil
}
func (e *Engine) checkPoints() {
	if e.NoBackup {
		return
	}
	entries, err := os.ReadDir(e.Backups)
	if err != nil {
		e.maintenance.Lock()
		e.maintenance.Error = "无法读取备份卷。以下为上次核验记录，请检查挂载和访问权限。"
		e.maintenance.Unlock()
		return
	}
	var out []Point
	bad := false
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".lamp") {
			continue
		}
		path := filepath.Join(e.Backups, entry.Name())
		b, x := e.unpack(path, filepath.Join(e.Guard, "backup.key"), false, false)
		if x != nil || b.ID+".lamp" != entry.Name() {
			bad = true
			continue
		}
		st, x := entry.Info()
		if x != nil {
			bad = true
			continue
		}
		out = append(out, Point{b.ID, b.At, b.Snapshot.Seq, len(b.Objects), st.Size()})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].At > out[j].At })
	a := &e.maintenance
	a.Lock()
	defer a.Unlock()
	a.Points = out
	a.Valid = 0
	if len(out) > 0 {
		a.Valid = out[0].At
		a.Attempt = max(a.Attempt, a.Valid)
	}
	if bad {
		a.Error = "部分恢复点未通过回读，已隔离。"
	}
}

// checkpoint owns a stopped instance. Rotation resumes on the next regular backup.
func (e *Engine) checkpoint() (err error) {
	if e.NoBackup {
		return denied
	}
	defer func() {
		if x := e.close(); x != nil {
			err = x
		}
	}()
	if e.head.Auth.Login == "" {
		return denied
	}
	e.checkPoints()
	if e.maintenance.Error != "" {
		return locked
	}
	_, err = e.createPoint(false)
	if e.maintenance.Error != "" {
		return locked
	}
	return err
}
func (e *Engine) backup() (*Bundle, error) { return e.createPoint(true) }
func (e *Engine) createPoint(rotate bool) (point *Bundle, err error) {
	if e.NoBackup {
		return nil, denied
	}
	e.progress("检查当前版本和容量", 0, 0)
	a := &e.maintenance
	a.Lock()
	a.Attempt = nowMS()
	a.Error = ""
	a.Unlock()
	defer func() {
		if err != nil {
			a.Lock()
			a.Error = "备份未通过校验。请检查空间、密钥和卷。"
			a.Unlock()
		}
	}()
	// The whole authoritative generation is one row. Pin it in one SQLite read,
	// validate the matching independent decision, then copy immutable reachable objects.
	e.files.Lock()
	defer e.files.Unlock()
	v, n, x := e.read()
	if x != nil || len(v.Stops) > 0 {
		return nil, conflict
	}
	var raw []byte
	if e.db.QueryRow("SELECT data FROM current WHERE seq=? AND stamp=? AND NOT EXISTS(SELECT 1 FROM pending)", v.S.Seq, v.S.Commit).Scan(&raw) != nil {
		return nil, conflict
	}
	proof := sum(raw)
	if !e.proven(v.S.Seq, v.S.Commit, proof) {
		return nil, invalid
	}
	var s State
	if json.Unmarshal(raw, &s) != nil {
		return nil, invalid
	}
	s.Auth = Credentials{}
	for _, d := range s.Devices {
		d.Proof = ""
		d.Code = ""
	}
	for _, d := range s.Dest {
		if d.Password != "" {
			d.NeedsPassword = true
			d.Password = ""
		}
	}
	for _, o := range s.Ops {
		o.Confirm = ""
		o.Docs = nil
		o.Intent.Password = ""
		o.Input = ""
		if o.State == "ready" || o.State == "review" {
			o.State = "blocked"
		}
	}
	b := &Bundle{Format: 1, ID: id(), Proof: proof, Stamp: s.Commit, At: n, Snapshot: &s}
	total := uint64(len(raw)) + 1<<20
	for h := range reachable(&s, n, "") {
		st, x := os.Stat(filepath.Join(e.Data, "objects", h))
		if x != nil {
			return nil, invalid
		}
		total += uint64(st.Size()) + 64
		b.Objects = append(b.Objects, h)
	}
	slices.Sort(b.Objects)
	if available(e.Backups) < total {
		return nil, invalid
	}
	keyfile := filepath.Join(e.Guard, "backup.key")
	c, x := cipherFor(keyfile)
	if x != nil {
		return nil, x
	}
	f, x := os.CreateTemp(e.Backups, ".writing-")
	if x != nil {
		return nil, x
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if x = writePart(f, c, encode(b), "lantern/full/1"); x != nil {
		return nil, x
	}
	for i, h := range b.Objects {
		if i%16 == 0 || i+1 == len(b.Objects) {
			e.progress("加密复制对象", i, len(b.Objects))
		}
		data, x := e.object(h)
		if x != nil {
			return nil, invalid
		}
		if x = writePart(f, c, data, b.ID+"/"+h); x != nil {
			return nil, x
		}
	}
	if f.Sync() != nil || f.Close() != nil {
		return nil, invalid
	}
	e.progress("解密回读并核验完整性", 0, 0)
	if _, x = e.unpack(f.Name(), keyfile, true, false); x != nil {
		return nil, x
	}
	if _, x = e.guard.Exec("INSERT INTO snapshots(id,seq,stamp,manifest) VALUES(?,?,?,?)", b.ID, b.Snapshot.Seq, b.Stamp, digest(b)); x != nil {
		return nil, x
	}
	if !e.registered(b) {
		return nil, invalid
	}
	if x = os.Rename(f.Name(), filepath.Join(e.Backups, b.ID+".lamp")); x != nil {
		return nil, x
	}
	dir, x := os.Open(e.Backups)
	if x != nil {
		return nil, x
	}
	defer dir.Close()
	if dir.Sync() != nil {
		return nil, invalid
	}
	e.progress("登记恢复点并检查保留份数", 0, 0)
	e.checkPoints()
	a.Lock()
	defer a.Unlock()
	if !slices.ContainsFunc(a.Points, func(p Point) bool { return p.Name == b.ID }) {
		return nil, invalid
	}
	if rotate && len(a.Points) > s.Settings.Keep {
		for _, p := range a.Points[s.Settings.Keep:] {
			if os.Remove(filepath.Join(e.Backups, p.Name+".lamp")) != nil {
				a.Error = "过期备份未清理，请检查卷权限。"
				return b, nil
			}
		}
		a.Points = a.Points[:s.Settings.Keep]
	}
	return b, nil
}
func stricter(x, y Policy) Policy {
	merge := func(x, y string) string {
		if x == "off" || y == "off" {
			return "off"
		}
		return x
	}
	return Policy{merge(x.Discover, y.Discover), merge(x.Index, y.Index), merge(x.Feed, y.Feed)}
}
func restorePlan(s *State, b *Bundle, target string, n int64, apply bool) ([]string, error) {
	old := b.Snapshot
	if s.Install != old.Install {
		return nil, invalid
	}
	if target != "" && (s.Dest[target] == nil || s.Dest[target].share() || old.Dest[target] == nil) {
		return nil, invalid
	}
	rows := []string{}
	for k, prior := range old.Dest {
		if target != "" && target != k {
			continue
		}
		d := s.Dest[k]
		label := prior.Name + " · " + k[:min(8, len(k))]
		if d == nil {
			rows = append(rows, label+"　未知或已删除，旧入口保持关闭")
			continue
		}
		if d.Status == "bin" || d.Status == "cleaning" || d.Status == "revoked" || d.state(n) == "expired" {
			rows = append(rows, label+"　沿用关闭状态")
			continue
		}
		if d.share() {
			protection := "保留当前保护"
			if d.Password == "" && prior.NeedsPassword {
				protection = "需要重设访问密码"
			}
			expiry := "原期限与现行期限均未设置"
			if end := minDeadline(prior.Deadline, d.Deadline); end != 0 {
				expiry = "采用较早截止时间 " + time.UnixMilli(end).UTC().Format(time.RFC3339)
			}
			rows = append(rows, label+"　暂停待复核，"+protection+"，"+expiry)
		} else {
			row := "保留现行授权，恢复后停用，需重新核对启用范围"
			if len(prior.Pages) == 0 {
				row = "备份中为空站，恢复站点设置后保持停用"
			}
			rows = append(rows, label+"　"+row)
		}
		for src := range d.Pages {
			if prior.Pages[src] == nil {
				rows = append(rows, label+"　"+src+" · 仅现状存在，保留并复核")
			}
		}
		sameCount := 0
		for src, a := range prior.Pages {
			current := d.Pages[src]
			if current == nil || current.Access != a.Access || current.Signature != a.Signature || current.Hold != "" || !current.Approved || !a.Approved || a.Hold != "" || (!d.fixed() && !s.permitted(a.Doc)) {
				rows = append(rows, label+"　"+src+" · 无共同授权或版本不同，跳过替换")
				continue
			}
			sameCount++
			rows = append(rows, label+"　"+src+" · 当前授权与附件交集，复核后开放")
			if apply {
				current.Policy = stricter(current.Policy, a.Policy)
				current.Order = a.Order
				current.ManualOrder = a.ManualOrder
				// Never import old access identities, presentation overrides, or dependency grants.
				if a.Body == current.Body {
					current.Body = a.Body
				}
			}
		}
		if sameCount == 0 && d.share() {
			rows = append(rows, label+"　成员交集为空，保留现有成员和限制")
		}
		if d.URL != prior.URL {
			rows = append(rows, label+"　入口不同，保留现占用，需核对地址")
		}
		if !apply {
			continue
		}
		d.Recovery++
		d.Epoch++
		d.Revision++
		d.pause()
		d.Redirects = nil
		d.Policy = stricter(d.Policy, prior.Policy)
		if d.share() {
			d.Status = "held"
			d.Session++
			d.Deadline = minDeadline(prior.Deadline, d.Deadline)
			if prior.NeedsPassword && d.Password == "" {
				d.NeedsPassword = true
			}
			if prior.state(n) == "expired" || d.state(n) == "expired" {
				d.Status = "expired"
			} else if prior.Status == "revoked" {
				d.Status = "revoked"
			}
		} else {
			d.Status = "stopped"
			d.Name = prior.Name
			d.Intro = prior.Intro
			d.Icon = prior.Icon
			d.Color = prior.Color
			if p := d.Pages[prior.Home]; p != nil && p.Hold == "" {
				d.Home = prior.Home
			}
		}
		cascade(d)
	}
	if target == "" {
		for k, d := range s.Dest {
			if old.Dest[k] == nil {
				rows = append(rows, d.Name+" · "+k[:min(8, len(k))]+"　备份后新增，保留现状并暂停")
				if apply {
					d.pause()
					d.Epoch++
					d.Revision++
					if d.Status == "live" {
						if d.share() {
							d.Status = "held"
							d.Session++
						} else {
							d.Status = "stopped"
						}
					}
				}
			}
		}
		rows = append(rows, "全平台　旧登录失效，设备暂停，重新授权后才能发布，旧任务不再生效")
		if apply {
			s.Recovery++
			s.Auth.Generation++
			s.Auth.Trusted = nil
			for _, dev := range s.Devices {
				if dev.Status != "revoked" {
					dev.Status = "paused"
					dev.Proof = ""
					dev.Generation++
					dev.Grants = map[string]Grant{}
				}
			}
		}
	}
	if apply {
		for _, op := range s.Ops {
			if (op.State == "ready" || op.State == "review") && (target == "" || op.Target == target) {
				op.State = "blocked"
				op.Confirm = ""
				op.Docs = nil
			}
		}
	}
	sort.Strings(rows)
	return rows, nil
}
func (e *Engine) maintain(p Principal, r Request) (any, error) {
	a := &e.maintenance
	if !a.job.TryLock() {
		return nil, limited
	}
	defer a.job.Unlock()
	return e.maintainLocked(p, r)
}
func (e *Engine) maintainLocked(p Principal, r Request) (any, error) {
	if e.NoBackup {
		return nil, denied
	}
	a := &e.maintenance
	v, n, x := e.read()
	if x != nil || p.check(v.S, n) != nil || p.ID != "author" {
		return nil, denied
	}
	if r.Action == "backup" {
		b, x := e.backup()
		if x != nil {
			return nil, x
		}
		return M{"Backup": b.ID, "At": b.At}, nil
	}
	if !keyRE.MatchString(r.Backup) {
		return nil, invalid
	}
	e.progress("核验所选恢复点", 0, 0)
	b, x := e.unpack(filepath.Join(e.Backups, r.Backup+".lamp"), filepath.Join(e.Guard, "backup.key"), false, false)
	if x != nil || b.ID != r.Backup {
		e.checkPoints()
		return nil, invalid
	}
	rows, x := restorePlan(v.S, b, r.Target, n, false)
	if x != nil {
		return nil, x
	}
	stamp := digest([]any{r.Backup, r.Target, v.S.Commit, rows})
	if r.Action == "drill" {
		a.Lock()
		a.Drill = n
		a.Unlock()
		return M{"Rows": rows, "Revision": v.S.Seq, "Plan": stamp, "Drill": n}, nil
	}
	if r.Action != "restore" || !r.Terminate || r.Revision != v.S.Seq || !same(stamp, r.Confirm) {
		return nil, conflict
	}
	e.progress("核对替换范围并准备对象", 0, 0)
	// Import objects privately before rotation may remove the chosen point.
	if _, x = e.unpack(filepath.Join(e.Backups, r.Backup+".lamp"), filepath.Join(e.Guard, "backup.key"), false, true); x != nil {
		return nil, x
	}
	prior, x := e.backup()
	if x != nil {
		return nil, x
	}
	e.progress("重新核权并保存恢复结果", 0, 0)
	barrier := Barrier{Kind: "destination", Target: r.Target}
	if r.Target == "" {
		barrier.Kind = "all"
	}
	k, x := e.stop(barrier, func(s *State, t int64) error {
		if s.Commit != v.S.Commit || p.check(s, t) != nil {
			return conflict
		}
		return nil
	})
	if x != nil {
		return nil, x
	}
	x = e.write(Change{Actor: "author", Op: r.ID, Action: "restore", Target: r.Target, Stop: k, Apply: func(s *State, t int64) error {
		if s.Commit != v.S.Commit || p.check(s, t) != nil {
			return conflict
		}
		_, x := restorePlan(s, b, r.Target, t, true)
		s.event(t, "author", r.Target, "restore", "", "held", 0)
		return x
	}, Final: func(_ *State, _ int64, blocks map[string]Barrier) error {
		if len(blocks) > 1 {
			return conflict
		}
		return nil
	}})
	return M{"Rows": rows, "Before": prior.ID, "State": "held"}, x
}

// Disaster import is only available during an explicitly new, independent installation.
func (e *Engine) importUnknown(path, keyfile string) error {
	if e.NoBackup {
		return denied
	}
	b, x := e.unpack(path, keyfile, true, true)
	if x != nil {
		return x
	}
	return e.write(Change{Action: "quarantine", Apply: func(s *State, t int64) error {
		if s.Seq != 0 || s.Auth.Login != "" || len(s.Dest) > 0 {
			return denied
		}
		for _, d := range b.Snapshot.Dest {
			if d.share() {
				continue
			}
			fresh := newDest(d.Kind)
			fresh.Name = d.Name
			fresh.Intro = d.Intro
			fresh.Note = "隔离候选，须从思源重新核权"
			fresh.URL = s.Settings.Base + "recovered-" + id()[:10] + "/"
			for k, a := range d.Pages {
				a.Approved = false
				a.Hold = "须从思源重新核权"
				a.Access = id()
				a.Old = nil
				a.Refs = nil
				for j := range a.Assets {
					a.Assets[j].View = id()
					a.Assets[j].Download = id()
					a.Assets[j].Thumb = id()
				}
				fresh.Pages[k] = a
				s.Barriers[k]++
			}
			s.Dest[fresh.ID] = fresh
		}
		return nil
	}})
}
func (e *Engine) scheduled() {
	if e.maintenanceClosed() {
		return
	}
	v, n, x := e.read()
	if x != nil {
		return
	}
	e.housekeep(v, n)
	for _, d := range v.S.Dest {
		if d.Status == "bin" && d.CleanAt <= n || d.Status == "cleaning" {
			_, _ = e.command(Principal{"author", v.S.Auth.Generation, n + 60000, v.S.Recovery}, Request{Action: "purge", ID: id(), Target: d.ID, Revision: d.Revision, Terminate: true})
		}
	}
	if e.NoBackup {
		return
	}
	a := &e.maintenance
	if !a.job.TryLock() {
		return
	}
	defer a.job.Unlock()
	a.Lock()
	last := max(a.Attempt, a.Valid)
	a.Unlock()
	if v.S.Auth.Login != "" && v.S.Settings.AutoBackup && n-last >= int64(24*time.Hour/time.Millisecond) {
		_, _ = e.backup()
	}
}
