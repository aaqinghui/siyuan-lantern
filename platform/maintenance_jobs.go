package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"strings"
)

// Only an authenticated author can request or inspect work. A separate
// operational receipt does not mutate the business revision during a drill.
// A restart may recover a summary, never a reusable restore confirmation.
type MaintenanceJob struct {
	ID, Action, Target, Backup, Before string
	State, Phase, Message              string
	Started, Finished                  int64
	Completed, Total                   int
}

func (e *Engine) openJobs() error {
	if _, x := e.guard.Exec("CREATE TABLE IF NOT EXISTS maintenance_jobs(id TEXT PRIMARY KEY, input TEXT NOT NULL, summary BLOB NOT NULL)"); x != nil {
		return x
	}
	var raw []byte
	if x := e.guard.QueryRow("SELECT summary FROM maintenance_jobs ORDER BY rowid DESC LIMIT 1").Scan(&raw); x == sql.ErrNoRows {
		return nil
	} else if x != nil {
		return x
	}
	var j MaintenanceJob
	if json.Unmarshal(raw, &j) != nil || !maintenanceID(j.ID) {
		return invalid
	}
	if j.State == "running" {
		j.State = "unknown"
		j.Message = "上次维护未留完整结果。请先检查恢复点、当前状态与独立记录。"
		j.Phase = "需要核实"
		if _, x := e.guard.Exec("UPDATE maintenance_jobs SET summary=? WHERE id=?", encode(j), j.ID); x != nil {
			return x
		}
	}
	e.maintenance.latest = j
	rows, x := e.guard.Query("SELECT summary FROM maintenance_jobs ORDER BY rowid DESC")
	if x != nil {
		return x
	}
	defer rows.Close()
	for rows.Next() {
		var data []byte
		var recent MaintenanceJob
		if rows.Scan(&data) != nil || json.Unmarshal(data, &recent) != nil {
			return invalid
		}
		if recent.Action == "backup" || recent.Before != "" {
			e.maintenance.Attempt = max(e.maintenance.Attempt, recent.Started)
		}
		if recent.Action == "drill" && recent.State == "done" {
			e.maintenance.Drill = max(e.maintenance.Drill, recent.Finished)
		}
		if e.maintenance.Attempt != 0 && e.maintenance.Drill != 0 {
			break
		}
	}
	return rows.Err()
}

func maintenanceID(k string) bool {
	return strings.HasPrefix(k, "mjob-") && keyRE.MatchString(k) && len(k) >= 20
}

func (e *Engine) progress(phase string, done, total int) {
	a := &e.maintenance
	a.Lock()
	defer a.Unlock()
	if a.latest.State == "running" {
		a.latest.Phase = phase
		a.latest.Completed = done
		a.latest.Total = total
	}
}

func (e *Engine) maintenanceStatus(p Principal, op string) (M, error) {
	if e.NoBackup {
		return nil, denied
	}
	if p.ID != "author" || !maintenanceID(op) {
		return nil, denied
	}
	a := &e.maintenance
	a.Lock()
	if a.latest.ID == op {
		result := M{"Job": a.latest}
		if a.generation == p.Generation && a.recovery == p.Recovery && a.details != nil {
			result["Result"] = a.details
		}
		a.Unlock()
		return result, nil
	}
	a.Unlock()
	var raw []byte
	var saved MaintenanceJob
	if e.guard.QueryRow("SELECT summary FROM maintenance_jobs WHERE id=?", op).Scan(&raw) != nil || json.Unmarshal(raw, &saved) != nil || saved.ID != op {
		return nil, denied
	}
	return M{"Job": saved}, nil
}

func (e *Engine) submitMaintenance(p Principal, r Request) (M, error) {
	if e.NoBackup {
		return nil, denied
	}
	if p.ID != "author" || !maintenanceID(r.ID) || r.Action != "backup" && r.Action != "drill" && r.Action != "restore" {
		return nil, invalid
	}
	v, n, x := e.read()
	if x != nil || p.check(v.S, n) != nil {
		return nil, denied
	}
	if r.Action != "backup" && !keyRE.MatchString(r.Backup) || r.Target != "" && !keyRE.MatchString(r.Target) {
		return nil, invalid
	}
	if r.Action == "backup" && (r.Backup != "" || r.Target != "") {
		return nil, invalid
	}
	if r.Action == "restore" && (!r.Terminate || !hashRE.MatchString(r.Confirm)) {
		return nil, review
	}
	// Never retain the reauthentication material or arbitrary extra fields.
	req := Request{ID: r.ID, Action: r.Action, Target: r.Target, Backup: r.Backup, Confirm: r.Confirm, Revision: r.Revision, Terminate: r.Terminate}
	input := digest([]any{v.S.Install, p.Generation, p.Recovery, req})
	var previous string
	err := e.guard.QueryRow("SELECT input FROM maintenance_jobs WHERE id=?", r.ID).Scan(&previous)
	if err == nil {
		if !same(input, previous) {
			return nil, conflict
		}
		return e.maintenanceStatus(p, r.ID)
	}
	if err != sql.ErrNoRows {
		return nil, locked
	}
	a := &e.maintenance
	if !a.job.TryLock() {
		return nil, limited
	}
	job := MaintenanceJob{ID: r.ID, Action: r.Action, Target: r.Target, Backup: r.Backup, State: "running", Phase: "已受理，正在核对", Started: n}
	if _, x = e.guard.Exec("INSERT INTO maintenance_jobs(id,input,summary) VALUES(?,?,?)", r.ID, input, encode(job)); x != nil {
		a.job.Unlock()
		return nil, conflict
	}
	a.Lock()
	a.latest, a.generation, a.recovery, a.details = job, p.Generation, p.Recovery, nil
	a.Unlock()
	go e.finishMaintenance(p, req, job)
	return M{"Job": job}, nil
}

func (e *Engine) finishMaintenance(p Principal, r Request, j MaintenanceJob) {
	a := &e.maintenance
	defer a.job.Unlock()
	result, err := e.maintainLocked(p, r)
	out, _ := result.(M)
	j.Finished = nowMS()
	j.State = "done"
	j.Phase = "操作完成"
	switch r.Action {
	case "backup":
		j.Backup, _ = out["Backup"].(string)
		j.Message = "新恢复点已通过回读。"
	case "drill":
		j.Message = "只读演练完成，在线内容与授权未改变。"
	case "restore":
		j.Before, _ = out["Before"].(string)
		j.Message = "恢复完成。请按当前权限逐处核对后复开。"
	}
	if err != nil {
		out = nil
		j.State = "failed"
		j.Phase = "未完成"
		j.Message = "请检查剩余空间、恢复点和卷状态，再重新核对。"
		if errors.Is(err, conflict) {
			j.Message = "现状或授权已变化。请刷新并重新演练。"
		}
		if errors.Is(err, authFailed) || errors.Is(err, denied) {
			j.Message = "管理资格需要重新核验。"
		}
		if errors.Is(err, locked) {
			j.State = "unknown"
			j.Message = "请核查独立记录与现状，勿重复执行。"
		}
	}
	if _, x := e.guard.Exec("UPDATE maintenance_jobs SET summary=? WHERE id=?", encode(j), j.ID); x != nil {
		j.State, j.Phase, j.Message = "unknown", "需要核实", "结果留证失败。请检查恢复点、独立记录与现状。"
		out = nil
	}
	a.Lock()
	a.latest, a.details = j, out
	a.Unlock()
}
