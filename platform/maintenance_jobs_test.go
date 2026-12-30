package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func awaitMaintenance(t *testing.T, e *Engine, p Principal, op string) M {
	t.Helper()
	until := time.Now().Add(15 * time.Second)
	for time.Now().Before(until) {
		result, x := e.maintenanceStatus(p, op)
		must(t, x)
		if result["Job"].(MaintenanceJob).State != "running" {
			return result
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatal("background operation did not end")
	return nil
}

func TestMaintenanceReconnectAndRestart(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	d := live(t, e, "manual", "service")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("A", "原稿"), sample("B", "无关稿"))
	actor := grantDevice(t, e, d.ID, "view", "preview")
	backup := Request{Action: "backup", ID: "mjob-" + id(), Mode: "background", Reauth: id()}
	e.files.Lock()
	held := true
	defer func() {
		if held {
			e.files.Unlock()
		}
	}()
	submitted, x := e.submitMaintenance(p, backup)
	must(t, x)
	job := submitted["Job"].(MaintenanceJob)
	if job.State != "running" || job.ID != backup.ID {
		t.Fatal("missing accepted receipt")
	}
	if _, x = e.maintenanceStatus(actor, job.ID); x != denied {
		t.Fatal("device could inspect maintenance")
	}
	same, x := e.submitMaintenance(p, backup)
	must(t, x)
	if same["Job"].(MaintenanceJob).ID != backup.ID {
		t.Fatal("repeated receipt replaced")
	}
	other := backup
	other.ID = "mjob-" + id()
	if _, x = e.submitMaintenance(p, other); x != limited {
		t.Fatal("second physical backup")
	}
	sendAction(t, e, p, Request{Action: "withdraw", Source: "A", Terminate: true})
	status(t, e, d.pageURL(d.Pages["A"]), 404, "", "原稿")
	status(t, e, d.pageURL(d.Pages["B"]), 200, "无关稿", "原稿")
	e.files.Unlock()
	held = false
	result := awaitMaintenance(t, e, p, job.ID)
	saved := result["Job"].(MaintenanceJob)
	if saved.State != "done" || saved.Backup == "" || len(e.maintenance.Points) != 1 {
		t.Fatal("unverified recovery point")
	}
	drill := Request{Action: "drill", ID: "mjob-" + id(), Mode: "background", Target: d.ID, Backup: saved.Backup}
	_, x = e.submitMaintenance(p, drill)
	must(t, x)
	ready := awaitMaintenance(t, e, p, drill.ID)
	plan := ready["Result"].(M)
	if plan["Plan"] == nil || plan["Revision"] != state(e).Seq {
		t.Fatal("missing current plan")
	}
	forged := drill
	forged.Target = ""
	if _, x = e.submitMaintenance(p, forged); x != conflict {
		t.Fatal("reused identifier across scopes")
	}
	var summary []byte
	var input string
	must(t, e.guard.QueryRow("SELECT input,summary FROM maintenance_jobs WHERE id=?", backup.ID).Scan(&input, &summary))
	if !hashRE.MatchString(input) || bytes.Contains(summary, []byte(backup.Reauth)) || strings.Contains(string(summary), "无关稿") {
		t.Fatal("unsafe operational log")
	}
	must(t, e.close())
	reopened, x := start(e.Config, false)
	must(t, x)
	defer reopened.close()
	next := author(reopened)
	recent, x := reopened.maintenanceStatus(next, drill.ID)
	must(t, x)
	if recent["Result"] != nil || recent["Job"].(MaintenanceJob).State != "done" {
		t.Fatal("restart issued old confirmation or lost summary")
	}
	replay, x := reopened.submitMaintenance(next, backup)
	must(t, x)
	if replay["Job"].(MaintenanceJob) != saved {
		t.Fatal("new point created by a replay")
	}
	status(t, reopened, d.pageURL(d.Pages["A"]), 404, "", "原稿")
}

func TestBackgroundRestoreRequiresFreshReview(t *testing.T) {
	e := testEngine(t)
	p := author(e)
	d := live(t, e, "manual", "newstate")
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("A", "第一个版本"))
	point, x := e.backup()
	must(t, x)
	drill, x := e.maintain(p, Request{Action: "drill", Target: d.ID, Backup: point.ID})
	must(t, x)
	plan := drill.(M)
	d = publishDocs(t, e, Intent{Target: d.ID}, sample("A", "后来的版本"))
	restore := Request{Action: "restore", ID: "mjob-" + id(), Target: d.ID, Backup: point.ID, Mode: "background", Terminate: true, Revision: plan["Revision"].(int64), Confirm: plan["Plan"].(string)}
	_, x = e.submitMaintenance(p, restore)
	must(t, x)
	result := awaitMaintenance(t, e, p, restore.ID)
	if result["Job"].(MaintenanceJob).State != "failed" || result["Result"] != nil {
		t.Fatal("stale plan accepted")
	}
	status(t, e, d.pageURL(d.Pages["A"]), 200, "后来的版本", "第一个版本")
	if len(e.maintenance.Points) != 1 {
		t.Fatal("outdated operation rotated a verified point")
	}
}

func TestObjectSizeAndTypeChecks(t *testing.T) {
	e := testEngine(t)
	b := []byte("合成对象")
	h, x := e.saveObject(b)
	must(t, x)
	file := filepath.Join(e.Data, "objects", h)
	moved := file + ".synthetic"
	must(t, os.Rename(file, moved))
	must(t, os.Symlink(moved, file))
	if _, x = e.object(h); x == nil {
		t.Fatal("linked object was accepted")
	}
	must(t, os.Remove(file))
	must(t, os.Rename(moved, file))
	must(t, os.Truncate(file, maxFile+1))
	if _, x = e.object(h); x == nil {
		t.Fatal("oversize object accepted")
	}
}
