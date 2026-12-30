package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Only .test hosts and loopback sockets, without writing or reusing a certificate.
func TestLocalTLSDomains(t *testing.T) {
	cfg := Config{Data: t.TempDir(), Guard: t.TempDir(), Backups: t.TempDir(), Base: "https://author.test/"}
	engine, x := start(cfg, true)
	must(t, x)
	defer engine.close()
	pub, priv, x := ed25519.GenerateKey(rand.Reader)
	must(t, x)
	leaf := &x509.Certificate{SerialNumber: big.NewInt(1), DNSNames: []string{"author.test", "wiki.test", "other.test"}, NotBefore: time.Now().Add(-time.Minute), NotAfter: time.Now().Add(time.Hour), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	raw, x := x509.CreateCertificate(rand.Reader, leaf, leaf, pub, priv)
	must(t, x)
	cert, x := x509.ParseCertificate(raw)
	must(t, x)
	roots := x509.NewCertPool()
	roots.AddCert(cert)
	srv := httptest.NewUnstartedServer(engine)
	srv.TLS = &tls.Config{Certificates: []tls.Certificate{{Certificate: [][]byte{raw}, PrivateKey: priv}}, MinVersion: tls.VersionTLS12}
	srv.StartTLS()
	defer srv.Close()
	jar, x := cookiejar.New(nil)
	must(t, x)
	transport := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}, DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 3 * time.Second}).DialContext(ctx, "tcp", srv.Listener.Addr().String())
	}}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Jar: jar, Timeout: 5 * time.Second, CheckRedirect: func(r *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }}
	post := func(endpoint string, r any, status int) M {
		req, x := http.NewRequest("POST", cfg.Base+"api/v1/"+endpoint, bytes.NewReader(encode(r)))
		must(t, x)
		req.Header.Set("Origin", "https://author.test")
		req.Header.Set("X-Lantern", "1")
		res, x := client.Do(req)
		must(t, x)
		defer res.Body.Close()
		if res.StatusCode != status {
			t.Fatalf("%s: %d want %d", endpoint, res.StatusCode, status)
		}
		var m M
		must(t, json.NewDecoder(res.Body).Decode(&m))
		return m
	}
	read := func(url string, code int, include, exclude string) {
		res, x := client.Get(url)
		must(t, x)
		defer res.Body.Close()
		body, x := io.ReadAll(res.Body)
		must(t, x)
		if res.StatusCode != code || !bytes.Contains(body, []byte(include)) || exclude != "" && bytes.Contains(body, []byte(exclude)) || !strings.Contains(res.Header.Get("Cache-Control"), "no-store") {
			t.Fatalf("domain response code %d want %d", res.StatusCode, code)
		}
	}
	p, x := os.ReadFile(filepath.Join(cfg.Guard, "claim"))
	must(t, x)
	secret := id()
	post("identity", Login{Action: "claim", Name: "本机测试", Password: secret, Zone: "Asia/Shanghai", Proof: string(p)}, 200)
	original := post("admin/action", Request{ID: id(), Action: "site", Kind: "wiki", Name: "隔离甲站", URL: cfg.Base + "wiki/"}, 200)
	other := post("admin/action", Request{ID: id(), Action: "site", Kind: "wiki", Name: "同域乙站", URL: cfg.Base + "second/"}, 200)
	d := state(engine).Dest[original["Target"].(string)]
	d = change(t, engine, d, Request{Action: "activate"})
	d = publishDocs(t, engine, Intent{Target: d.ID}, sample("A", "本站独有"))
	neighbor := state(engine).Dest[other["Target"].(string)]
	neighbor = change(t, engine, neighbor, Request{Action: "activate"})
	current := d.pageURL(d.Pages["A"])
	read(current, 200, "本站独有", "同域乙站")
	req := Request{ID: id(), Action: "editSite", Target: d.ID, Revision: d.Revision, Name: d.Name, URL: "https://wiki.test/"}
	post("admin/action", req, 409)
	read(current, 200, "本站独有", "")
	proof := post("admin/action", Request{Action: "domain", URL: req.URL}, 200)
	read(strings.Replace(proof["Address"].(string), "wiki.test", "other.test", 1), 404, "", "入口已到达")
	read(proof["Address"].(string), 200, "入口已到达", "本站独有")
	req.Challenge = proof["Challenge"].(string)
	post("admin/action", req, 200)
	d = state(engine).Dest[d.ID]
	read(current, 404, "", "本站独有")
	read(d.pageURL(d.Pages["A"]), 200, "本站独有", "同域乙站")
	read("https://wiki.test/admin/", 404, "", "发布管理")
	read("https://other.test/", 404, "", "隔离甲站")
	read(neighbor.URL, 200, "同域乙站", "本站独有")
	read("https://wiki.test/not-a-site/", 404, "", "本站独有")
	read(proof["Address"].(string), 404, "", "入口已到达")
}
