package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"runtime/debug"
	"strings"
	"syscall"
	"time"
	_ "time/tzdata"
)

func env(k, v string) string {
	if s := os.Getenv(k); s != "" {
		return s
	}
	return v
}
func main() {
	syscall.Umask(0077)
	init := flag.Bool("init", false, "在独立空卷建立新平台，然后退出")
	refresh := flag.Bool("renew-claim", false, "部署者为尚未认领的平台更换认领证明")
	recover := flag.Bool("reset-author", false, "部署者重置管理身份并吊销设备")
	bundle := flag.String("import", "", "配合 -init 从旧备份隔离导入")
	backupKey := flag.String("key-file", "", "独立保存的旧备份密钥文件")
	checkpoint := flag.Bool("checkpoint", false, "停服后另建并回读加密恢复点，不清理旧备份")
	inspect := flag.Bool("inspect", false, "停服后只读检查提交证据，不复开访问")
	live := flag.Bool("verify-live", false, "仅在原卷只读挂载上核对运行中的无备份安装")
	stopped := flag.Bool("verify-stopped", false, "仅在原卷只读挂载上核对已停机的无备份安装")
	witness := flag.Int64("witness-sequence", 0, "只读核验时同时返回指定已见序号的裁决摘要")
	flag.Parse()
	flag.Visit(func(f *flag.Flag) {
		if f.Name == "witness-sequence" && (*witness < 1 || !(*live || *stopped)) {
			log.Fatal("裁决序号仅适用于只读原卷核验")
		}
	})
	cfg := Config{Data: env("DATA_DIR", "var/data"), Guard: env("GUARD_DIR", "var/guard"), Base: env("PUBLIC_URL", "http://127.0.0.1:8844/"), Listen: env("LISTEN", "127.0.0.1:8844"), TLSCert: os.Getenv("TLS_CERT"), TLSKey: os.Getenv("TLS_KEY"), Proxy: os.Getenv("TRUSTED_PROXY")}
	if err := configureStorage(&cfg); err != nil {
		log.Fatal(err)
	}
	if cfg.NoBackup && (*checkpoint || *bundle != "" || *backupKey != "") {
		log.Fatal("无备份实例不允许创建或导入恢复点")
	}
	if *live || *stopped {
		if *live && *stopped || *inspect || *init || *refresh || *recover || *bundle != "" || *backupKey != "" || *checkpoint || !cfg.NoBackup {
			log.Fatal("只读核验参数冲突")
		}
		if err := printVolumeProof(cfg, *live, *witness); err != nil {
			log.Fatal("无备份实例核验失败，禁止切换")
		}
		return
	}
	profile := os.Getenv("LANTERN_PROFILE")
	if profile != "" && profile != "small" {
		log.Fatal("未知运行配置")
	}
	cfg.Small = profile == "small"
	if *checkpoint && (*inspect || *init || *refresh || *recover || *bundle != "" || *backupKey != "") {
		log.Fatal("备份不能与其他维护命令合用")
	}
	if *inspect {
		if x := inspectEvidence(cfg); x != nil {
			log.Fatal("证据不完整，请保持隔离。")
		}
		return
	}
	if *bundle != "" && (!*init || *backupKey == "") {
		log.Fatal("恢复只能导入新安装，需独立密钥文件")
	}
	if cfg.Proxy != "" && net.ParseIP(cfg.Proxy) == nil {
		log.Fatal("请设置唯一的可信代理 IP")
	}
	if strings.HasPrefix(cfg.Base, "https:") && cfg.Proxy == "" && cfg.TLSCert == "" {
		log.Fatal("HTTPS 入口需要 TLS 证书或登记代理")
	}
	if strings.HasPrefix(cfg.Base, "http:") && cfg.Proxy != "" {
		log.Fatal("代理必须对外使用 HTTPS")
	}
	e, x := start(cfg, *init)
	if x != nil {
		log.Fatal(x)
	}
	if *checkpoint {
		if err := e.checkpoint(); err != nil {
			log.Fatal("恢复点校验失败，保持隔离")
		}
		fmt.Println("verified")
		return
	}
	if *init || *refresh || *recover {
		if *bundle != "" {
			x = e.importUnknown(*bundle, *backupKey)
		}
		if !*init {
			claim := id()
			x = e.write(Change{Action: "renew", Apply: func(s *State, t int64) error {
				if s.Auth.Login != "" && !*recover {
					return denied
				}
				s.Auth = Credentials{Claim: sum([]byte(claim)), ClaimUntil: t + 1800000, Generation: s.Auth.Generation + 1}
				s.Recovery++
				for _, d := range s.Devices {
					d.Status = "revoked"
					d.Proof = ""
				}
				for _, d := range s.Dest {
					d.pause()
				}
				return privateFile(e.Guard, "claim", []byte(claim))
			}})
		}
		if stop := e.close(); x != nil || stop != nil {
			log.Fatal("初始化或恢复未完成，请核对独立卷与参数")
		}
		fmt.Println("请在 30 分钟内使用独立保护卷的 claim 文件完成认领。")
		return
	}
	if _, x = os.Stat("dist/admin/index.html"); x != nil {
		e.close()
		log.Fatal("缺少后台资源，请先执行 npm run build")
	}
	if !cfg.Small {
		e.warm()
	}
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer cancel()
	if cfg.Small {
		go func() {
			timer := time.NewTicker(time.Second)
			defer timer.Stop()
			for {
				select {
				case <-ctx.Done():
					return
				case t := <-timer.C:
					at := e.auth.trimAt.Load()
					if at > 0 && t.UnixNano() >= at && len(e.auth.readers) == 0 && len(e.auth.authors) == 0 && e.auth.trimAt.CompareAndSwap(at, 0) {
						debug.FreeOSMemory()
					}
				}
			}
		}()
	}
	srv := &http.Server{Addr: cfg.Listen, Handler: e, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 90 * time.Second, WriteTimeout: 5 * time.Minute, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 16 << 10, ErrorLog: log.New(silentLog{}, "", 0)}
	done := make(chan bool)
	if !cfg.NoBackup {
		e.maintenance.job.Lock()
		e.maintenance.Checking = true
	}
	go func() {
		defer close(done)
		if !cfg.NoBackup {
			e.checkPoints()
			e.maintenance.Lock()
			e.maintenance.Checking = false
			e.maintenance.Unlock()
			e.maintenance.job.Unlock()
		}
		ticker := time.NewTicker(time.Minute)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				e.scheduled()
			}
		}
	}()
	go func() { <-ctx.Done(); _ = srv.Shutdown(context.Background()) }()
	fmt.Println("灯台 · 本地服务已启动")
	if cfg.TLSCert != "" {
		x = srv.ListenAndServeTLS(cfg.TLSCert, cfg.TLSKey)
	} else {
		x = srv.ListenAndServe()
	}
	cancel()
	<-done
	_ = srv.Shutdown(context.Background())
	if err := e.close(); err != nil {
		log.Fatal(err)
	}
	if x != http.ErrServerClosed {
		log.Fatal("监听失败，请检查地址和证书")
	}
}

type silentLog struct{}

func (silentLog) Write(b []byte) (int, error) { return len(b), nil }
