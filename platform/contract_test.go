package main

import (
	"bytes"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestDeviceContractGatesWritesAndKeepsReadAccess(t *testing.T) {
	e := testEngine(t)
	p := grantDevice(t, e, "new", "view", "preview", "create")
	proof := id() + id()
	must(t, e.write(Change{Action: "fixture", Apply: func(s *State, n int64) error { s.Devices[p.ID].Proof = sum([]byte(proof)); return nil }}))
	call := func(path string, r any, version string, code int) string {
		t.Helper()
		req := httptest.NewRequest("POST", e.Base+"api/v1/device/"+path, bytes.NewReader(encode(r)))
		req.Header.Set("X-Lantern", "1")
		req.Header.Set("X-Device", p.ID)
		req.Header.Set("X-Proof", proof)
		if version != "" {
			req.Header.Set("X-Lantern-Contract", version)
		}
		w := httptest.NewRecorder()
		e.ServeHTTP(w, req)
		if w.Code != code {
			t.Fatalf("protocol status = %d want %d", w.Code, code)
		}
		return w.Body.String()
	}
	description := call("pair", Login{Action: "capabilities"}, "", 200)
	if !strings.Contains(description, "\"Rules\":3") || strings.Contains(description, e.Base) {
		t.Fatal("unexpected public capability fields")
	}
	for _, version := range []string{"", "1.3-content1-rules3-birth-cells-checks-preview-edits-delete-witness-diff-guardrefs", "1.1-content2-rules2-birth-cells-checks-preview", "1.2-content1-rules3-birth-cells-checks-preview-edits-delete-witness", "2.0"} {
		call("pair", Login{Action: "pair", Name: "过期端", Proof: proof}, version, 412)
		call("upload", M{}, version, 412)
		call("action", Request{Action: "begin", ID: id(), Intent: Intent{Target: "new", Root: "book", Kind: "book", Sources: []string{"A"}}}, version, 412)
		call("action", Request{Action: "reportCheck"}, version, 412)
		if !strings.Contains(call("action", Request{Action: "snapshot"}, version, 200), "\"Contract\"") {
			t.Fatal("read-only inspection lost")
		}
	}
	if len(state(e).Ops) != 0 || len(state(e).Devices) != 1 {
		t.Fatal("incompatible write took effect")
	}
	call("action", Request{Action: "reportCheck"}, publicationContract, 200)
}
