// Run from platform/. Capture only modules used by this target's server build.
package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}
func main() {
	targetOS, targetArch, output := runtime.GOOS, runtime.GOARCH, filepath.Join("artifacts", "NOTICE-go.txt")
	if len(os.Args) == 4 {
		targetOS, targetArch, output = os.Args[1], os.Args[2], os.Args[3]
		if targetOS != "linux" || targetArch != "amd64" && targetArch != "arm64" {
			panic("unsupported cross target")
		}
		must(os.Setenv("GOOS", targetOS))
		must(os.Setenv("GOARCH", targetArch))
		must(os.Setenv("CGO_ENABLED", "1"))
	}
	var out bytes.Buffer
	fmt.Fprintln(&out, "灯台服务端 · 本机构建第三方声明")
	fmt.Fprintln(&out, "构建目标", targetOS, targetArch, runtime.Version())
	fmt.Fprintln(&out, "以下为实际编译依赖的原文声明。项目与基础系统的分发许可另行核定。")
	notice := func(name, root string) {
		fmt.Fprintf(&out, "\n===== %s =====\n", name)
		text, err := os.ReadFile(filepath.Join(root, "LICENSE"))
		must(err)
		out.Write(text)
		out.WriteByte('\n')
		if extra, err := os.ReadFile(filepath.Join(root, "PATENTS")); err == nil {
			out.Write(extra)
			out.WriteByte('\n')
		}
	}
	goDir := runtime.GOROOT()
	if _, err := os.Stat(filepath.Join(goDir, "LICENSE")); os.IsNotExist(err) && filepath.Base(goDir) == "libexec" {
		goDir = filepath.Dir(goDir)
	}
	notice("Go · https://go.dev/dl/", goDir)
	data, err := exec.Command("go", "list", "-deps", "-tags", "sqlite_fts5", "-f", "{{with .Module}}{{if not .Main}}{{.Path}}\t{{.Version}}\t{{.Dir}}{{end}}{{end}}", ".").Output()
	must(err)
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	slices.Sort(lines)
	for _, line := range slices.Compact(lines) {
		if line == "" {
			continue
		}
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) != 3 || parts[1] == "" {
			panic("missing module metadata")
		}
		notice(parts[0]+" "+parts[1]+" · https://pkg.go.dev/"+parts[0]+"@"+parts[1], parts[2])
	}
	fmt.Fprintln(&out, "\nSQLite · embedded by go-sqlite3 · Public domain · https://sqlite.org/copyright.html")
	fmt.Fprintln(&out, "IANA time zone data · provided through Go time/tzdata · https://www.iana.org/time-zones")
	must(os.MkdirAll("artifacts", 0755))
	must(os.WriteFile(output, out.Bytes(), 0644))
}
