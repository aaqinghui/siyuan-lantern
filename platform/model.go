package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/url"
	"regexp"
	"slices"
	"strings"
	"time"

	"golang.org/x/net/idna"
)

type M = map[string]any
type fault struct {
	Code            int
	Reason, Message string
}

func (f *fault) Error() string { return f.Message }

var (
	denied     = &fault{404, "unavailable", "该操作不可用，请在后台核对授权。"}
	conflict   = &fault{409, "conflict", "基准或影响已变化，请重新核对并预览。"}
	invalid    = &fault{422, "invalid", "材料不完整或格式有误，请修正后重试。"}
	expired    = &fault{409, "expired", "已过期或关闭，请另建分享。"}
	locked     = &fault{503, "uncertain", "结果待核实，请按原操作号查询，勿重复发布。"}
	authFailed = &fault{401, "auth", "身份验证未通过或已失效，请重新验证。"}
	limited    = &fault{429, "busy", "请求较多，请稍后再试。"}
	review     = &fault{403, "review", "此操作需要作者在 Web 后台重新核对。"}
)

func id() string { return hex.EncodeToString(randBytes(18)) }
func randBytes(n int) []byte {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return b
}
func sum(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }
func encode(x any) []byte {
	b, e := json.Marshal(x)
	if e != nil {
		panic(e)
	}
	return b
}
func digest(x any) string { return sum(encode(x)) }
func clone[T any](x T) T {
	var y T
	if err := json.Unmarshal(encode(x), &y); err != nil {
		panic(err)
	}
	return y
}

var keyRE = regexp.MustCompile("^[a-zA-Z0-9_-]{1,96}$")
var aliasRE = regexp.MustCompile("^[a-z0-9][a-z0-9-]{0,62}$")
var hashRE = regexp.MustCompile("^[a-f0-9]{64}$")
var reserved = strings.Fields("admin api s static healthz readyz p file search feed sitemap proof assets preview")

func canonical(raw string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || strings.ContainsAny(raw, "#%\\") || strings.Contains(u.Path, "//") {
		return "", invalid
	}
	host, err := idna.Lookup.ToASCII(strings.ToLower(strings.TrimSuffix(u.Hostname(), ".")))
	if err != nil || host == "" || strings.HasSuffix(host, ".") || strings.Contains(host, "..") || strings.HasSuffix(u.Host, ":") {
		return "", invalid
	}
	if u.Scheme != "https" && !(u.Scheme == "http" && (host == "localhost" || net.ParseIP(host).IsLoopback())) {
		return "", invalid
	}
	port := u.Port()
	if strings.Contains(host, ":") {
		host = "[" + host + "]"
	}
	if port != "" && !(port == "443" && u.Scheme == "https" || port == "80" && u.Scheme == "http") {
		host += ":" + port
	}
	path := strings.Trim(strings.ToLower(u.Path), "/")
	if path != "" && (!aliasRE.MatchString(path) || slices.Contains(reserved, path)) {
		return "", invalid
	}
	if path != "" {
		path += "/"
	}
	return u.Scheme + "://" + host + "/" + path, nil
}
func rootOf(raw string) string    { u, _ := url.Parse(raw); return u.Scheme + "://" + u.Host + "/" }
func key(actor, op string) string { return actor + "/" + op }
func minDeadline(x, y int64) int64 {
	if x == 0 || y > 0 && y < x {
		return y
	}
	return x
}

type Settings struct {
	Name, Zone, Base            string
	Retention, Days, Keep       int
	AutoBackup, PasswordDefault bool
}
type Credentials struct {
	Trusted                map[string]Session `json:",omitempty"`
	Claim, Login, Recovery string
	ClaimUntil, Generation int64
	Draft                  *Settings
}
type Grant struct {
	Manual                          map[string]ManualGrant
	Rights, Members, Roots, Blocked []string
	Epoch                           int64
}

func (g Grant) has(r string) bool { return slices.Contains(g.Rights, r) }
func (g Grant) complete() bool    { return g.full() && len(g.Roots) == 0 && len(g.Blocked) == 0 }
func (g Grant) full() bool        { return len(g.Members) == 0 && g.has("view") && g.has("preview") }
func (g Grant) allows(doc Doc) bool {
	if len(g.Members) > 0 && !slices.Contains(g.Members, doc.Source) {
		return false
	}
	for _, k := range g.Blocked {
		if doc.under(k) {
			return false
		}
	}
	if len(g.Roots) == 0 {
		return true
	}
	for _, k := range g.Roots {
		if doc.under(k) {
			return true
		}
	}
	return false
}

type ManualGrant struct {
	Denied bool
	Epoch  int64
}

func (g Grant) manual(doc Doc) bool {
	for k, entry := range g.Manual {
		if entry.Denied && doc.under(k) {
			return false
		}
	}
	return true
}

type Device struct {
	RequestedAt                           int64  `json:",omitempty"`
	Requested                             string `json:",omitempty"`
	ID, Name, Proof, Status, Code, Origin string
	Created, Until, Generation            int64
	Grants                                map[string]Grant
}
type Observer struct {
	ID, Device, Root, Class string
	Exclude                 []string
	Epoch                   int64
}
type Fact struct {
	Birth                     string `json:",omitempty"`
	Device, Rule, Kind, Proof string
	Order, Epoch, Version     int64
	Path                      []string
}
type Scope struct {
	Root, Mode, Owner, Kind string
	Epoch, Started          int64
	Baseline                map[string]string
}
type Policy struct{ Discover, Index, Feed string }

func (p Policy) visible(site Policy) bool { return site.Discover == "on" && p.Discover != "off" }
func (p Policy) index(site Policy) bool {
	return p.visible(site) && site.Index == "on" && p.Index != "off"
}
func (p Policy) feed(site Policy) bool {
	return p.visible(site) && site.Feed == "on" && p.Feed != "off"
}
func (p Policy) valid() bool {
	for _, v := range []string{p.Discover, p.Index, p.Feed} {
		if v != "" && v != "on" && v != "off" {
			return false
		}
	}
	return true
}

type Asset struct {
	InputHash                                      string `json:",omitempty"`
	Name, Hash, Type, View, Download, Thumb, Small string
	Size                                           int64
}
type Reference struct {
	Source, Block, Access, Signature string
	Required                         bool
}
type Doc struct {
	SourceBodyMark                                            string             `json:",omitempty"`
	Selections                                                []DynamicSelection `json:",omitempty"`
	SourceTitleMark                                           string             `json:",omitempty"`
	SourceOrderMark                                           string             `json:",omitempty"`
	TitleFixed                                                bool               `json:",omitempty"`
	TableEvidence                                             []string           `json:",omitempty"`
	Snippets                                                  map[string]string
	Source, Title, Body, Alias, Parent, Summary, Cover, Stamp string
	Ancestors, Tags, Blocks                                   []string
	Order                                                     int
	Assets                                                    []Asset
	Refs                                                      []Reference
}

func (d Doc) under(k string) bool { return d.Source == k || slices.Contains(d.Ancestors, k) }

type Page struct {
	Doc
	Access, Signature, Override, Hold, Primary string
	Old, Roots                                 []string
	Policy                                     Policy
	Approved, Pinned, ManualOrder              bool
	First, Updated, Version                    int64
}

func (p *Page) title() string {
	if p.Override != "" {
		return p.Override
	}
	return p.Title
}

type Destination struct {
	ID, Kind, Name, Intro, Icon, Color, Home, URL, Status, Note string
	Redirects, Exclude                                          []string
	Policy                                                      Policy
	Pages                                                       map[string]*Page
	First, Removed                                              map[string]int64
	Scopes                                                      map[string]*Scope
	Epoch, Revision, Recovery, Deleted, CleanAt, Created        int64
	Follow, Single, NeedsPassword                               bool
	Password                                                    string
	Deadline, Session                                           int64
}

func (d *Destination) share() bool { return d.Kind == "share" }
func (d *Destination) fixed() bool { return d.share() && !d.Follow }
func (d *Destination) active(now int64) bool {
	return d != nil && d.Status == "live" && (d.Deadline == 0 || now < d.Deadline) && !d.NeedsPassword
}
func (d *Destination) state(now int64) string {
	if d.share() && d.Deadline != 0 && now >= d.Deadline && d.Status != "revoked" {
		return "expired"
	}
	return d.Status
}
func (d *Destination) excluded(doc Doc) bool {
	for _, s := range d.Exclude {
		if doc.under(s) {
			return true
		}
	}
	return false
}
func (d *Destination) pageURL(p *Page) string { return d.URL + "p/" + p.Alias + "/" + p.Access }
func (d *Destination) pause() {
	for _, s := range d.Scopes {
		s.Mode = "manual"
		s.Epoch++
	}
}
func newDest(kind string) *Destination {
	return &Destination{ID: id(), Kind: kind, Status: "draft", Revision: 1, Epoch: 1, Policy: Policy{Discover: "on", Index: "off", Feed: "off"}, Pages: map[string]*Page{}, First: map[string]int64{}, Removed: map[string]int64{}, Scopes: map[string]*Scope{}, Color: "pine", Icon: "册"}
}

type Intent struct {
	Expand                                           bool `json:",omitempty"`
	Target, Root, Kind, Mode, Name, Password, Parent string
	Sources, Remove                                  []string
	Follow, Single, Auto, Terminate, Republish       bool
	Deadline, Duration                               int64
}
type Operation struct {
	Staged                                                                int64 `json:",omitempty"`
	Published                                                             map[string]string
	GrantEpoch                                                            int64
	ID, Actor, Action, State, Input, Base, Confirm, Target, Result, Stage string
	Intent                                                                Intent
	Docs                                                                  []Doc
	Children, Effects                                                     []string
	Created, Until, Effective, Accepted, Checked                          int64
}
type Event struct {
	At, Version                           int64
	Actor, Target, Action, Source, Result string
}
type State struct {
	Version             int
	Install, Commit     string
	Seq, Time, Recovery int64
	Settings            Settings
	Auth                Credentials
	Dest                map[string]*Destination
	Devices             map[string]*Device
	Ops                 map[string]*Operation
	Barriers            map[string]int64
	Retired             map[string]bool
	Observers           map[string]Observer
	Facts               map[string]Fact
	Events              []Event
	NoBackup            bool `json:"NoBackup,omitempty"`
}

func (s *State) event(t int64, actor, target, action, src, result string, v int64) {
	s.Events = append(s.Events, Event{t, v, actor, target, action, src, result})
}
func (s *State) grant(actor, target string) Grant {
	if actor == "author" {
		return Grant{Rights: strings.Fields("view preview create publish update sync protect remove revoke withdraw")}
	}
	dev := s.Devices[actor]
	if dev == nil || dev.Status != "active" {
		return Grant{}
	}
	return dev.Grants[target]
}
func (s *State) route(address, except string, reuse bool) error {
	for _, d := range s.Dest {
		if d.ID != except && (d.URL == address || slices.Contains(d.Redirects, address)) {
			return &fault{409, "occupied", "入口已被占用，请更换路径或检查回收站。"}
		}
	}
	if s.Retired[address] && !reuse {
		return &fault{409, "reuse", "此入口曾使用过，旧书签可能指向新站。请明确确认再用。"}
	}
	return nil
}
func initial(base, claim string, now int64) *State {
	return &State{Version: 1, Install: id(), Commit: id(), Time: now, Settings: Settings{"灯台", "Asia/Shanghai", base, 30, 7, 7, true, false}, Auth: Credentials{Claim: sum([]byte(claim)), ClaimUntil: now + 1800000, Generation: 1}, Dest: map[string]*Destination{}, Devices: map[string]*Device{}, Ops: map[string]*Operation{}, Barriers: map[string]int64{}, Retired: map[string]bool{}, Observers: map[string]Observer{}, Facts: map[string]Fact{}}
}
func (s *State) valid() error {
	if s.NoBackup && (s.Settings.AutoBackup || s.Settings.Keep != 0) {
		return storageMismatch
	}
	if s.Version != 1 || s.Install == "" || s.Commit == "" || s.Dest == nil || s.Barriers == nil || s.Ops == nil {
		return errors.New("数据版本或权限记录无效")
	}
	if _, err := time.LoadLocation(s.Settings.Zone); err != nil {
		return invalid
	}
	for k, d := range s.Dest {
		if d == nil || k != d.ID || d.Pages == nil || d.Scopes == nil || !d.Policy.valid() || d.share() && d.Status == "live" && len(d.Pages) == 0 {
			return invalid
		}
		for src, p := range d.Pages {
			if p == nil || p.Source != src || p.Access == "" || !hashRE.MatchString(p.Body) || !p.Policy.valid() {
				return invalid
			}
		}
	}
	return nil
}
