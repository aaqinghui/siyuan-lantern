import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync,
  readdirSync,
  readFileSync,
  lstatSync,
  mkdirSync,
  writeFileSync,
} from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";
import { unzipSync } from "fflate";

const hash = (b) => createHash("sha256").update(b).digest("hex");
const fields = [
  "source",
  "version",
  "owner",
  "terms",
  "change",
  "notice",
  "sourceOffer",
  "usage",
];
export function check(scope, files, manifest, license) {
  const errors = [];
  if (!["personal", "source", "distribution"].includes(scope))
    errors.push("unknown-scope");
  if (scope !== "personal" && !license) errors.push("license-undecided");
  const seen = new Set();
  for (const file of files) {
    const entry = manifest.find((r) => r.path === file.path);
    if (
      seen.has(file.path) ||
      !entry ||
      fields.some((f) => !entry[f]) ||
      entry.sha256 !== hash(file.bytes) ||
      entry.usage !== scope ||
      entry.terms === "unverified"
    )
      errors.push("inventory:" + file.path);
    if (
      /(?:^|[^\w])(?:gh[pousr]_[a-zA-Z0-9]{20,}|sk-[a-zA-Z0-9_-]{22,}|-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----|(?:cookie|authorization|password|recovery|secret)\s*[:=]\s*["']?[A-Za-z0-9_\-]{18,}|SYNTHETIC_(?:SESSION|PRIVATE_NOTE|AUTH|ASSET|BACKUP|ADDRESS))/.test(
        file.bytes.toString(),
      )
    )
      errors.push("sensitive:" + file.path);
    seen.add(file.path);
  }
  if (manifest.length !== seen.size || manifest.some((r) => !seen.has(r.path)))
    errors.push("reverse-inventory");
  return errors;
}
const walk = (path) =>
  readdirSync(path, { withFileTypes: true }).flatMap((f) => {
    if (
      [
        "node_modules",
        "artifacts",
        "test-results",
        "var",
        "dist",
        "package.zip",
        "lantern",
        ".DS_Store",
      ].includes(f.name)
    )
      return [];
    const name = path === "." ? f.name : path + "/" + f.name;
    if (
      f.isSymbolicLink() ||
      /(?:^|\/)(?:\.env|.*\.(?:lamp|db|key|log|dmg|pem))$/.test(name)
    )
      throw Error("Excluded material: " + name);
    if (f.isDirectory()) return walk(name);
    return [{ path: name, bytes: readFileSync(name) }];
  });
const json = (f) => JSON.parse(readFileSync(f, "utf8"));
export function classify(file, origin) {
  const h = hash(file.bytes);
  const known = origin.files[file.path];
  if (!known) throw Error("Unregistered input: " + file.path);
  const prior = known.fromSnapshot;
  if (!prior && !known.record)
    throw Error("Input without provenance: " + file.path);
  if (known.lockedHash && known.lockedHash !== h)
    throw Error("Unreviewed material change: " + file.path);
  return {
    path: file.path,
    sha256: h,
    version: origin.version,
    usage: "personal",
    source: known.record || origin.baseline + "!/" + file.path,
    owner: known.custodian || origin.custodian,
    copyrightHolder:
      known.copyrightHolder ||
      (file.path.startsWith("verification/")
        ? null
        : origin.selfAttribution || null),
    terms: known.terms || origin.authority,
    change: prior
      ? prior === h
        ? "unchanged since baseline"
        : "modified against baseline"
      : "separately registered",
    notice: known.notice || origin.notice,
    sourceOffer: "platform/" + file.path,
    baseSHA256: prior || null,
  };
}
function audit() {
  const origin = json("verification/origins.json");
  const packageMeta = json("package.json");
  const runtime = json("artifacts/ui-modules.json");
  const runtimeNames = new Set(runtime.map((r) => r.name));
  const files = walk(".");
  const inventory = files.map((f) => classify(f, origin));
  const problems = [];
  if (
    origin.version !== packageMeta.version ||
    Object.keys(origin.files).length !== inventory.length ||
    !origin.authority
  )
    problems.push("source-boundary-mismatch");
  execFileSync(process.execPath, ["tools/check.mjs"], { stdio: "pipe" });
  const archive = readFileSync("package.zip");
  const zip = Object.entries(unzipSync(archive)).map(([name, bytes]) => ({
    path: "package.zip/" + name,
    bytes: Buffer.from(bytes),
  }));
  const assets = walk("dist/admin");
  for (const file of [...zip, ...assets]) {
    const admin = file.path.startsWith("dist/admin/");
    const original = admin
      ? "admin/src + " + runtime.map((r) => r.name + "@" + r.version).join(", ")
      : file.path.replace("package.zip/", "plugin/");
    const compiled = !admin && /^plugin\/index\.(?:js|css)$/.test(original);
    if (
      !compiled &&
      !admin &&
      (!origin.files[original] ||
        hash(
          original === "plugin/README.md" && existsSync("../LICENSE")
            ? readFileSync(original, "utf8") +
                "\n\n## 许可\n\n" +
                readFileSync("../LICENSE", "utf8")
            : readFileSync(original),
        ) !== hash(file.bytes))
    )
      problems.push("unmapped bundle asset " + file.path);
    inventory.push({
      path: file.path,
      version: packageMeta.version,
      usage: "personal",
      source: compiled ? "plugin/src (siyuan external)" : original,
      sha256: hash(file.bytes),
      owner: admin ? origin.custodian + " + Vue authors" : origin.custodian,
      copyrightHolder: admin ? null : origin.selfAttribution || null,
      change:
        admin || compiled
          ? "compiled"
          : original === "plugin/README.md"
            ? "copied with project notice"
            : "copied",
      notice: admin ? "artifacts/NOTICE-ui.txt" : origin.notice,
      sourceOffer: admin
        ? "platform/admin + application-sources.tar.gz"
        : "platform/plugin",
      terms: admin ? origin.authority + " + MIT" : origin.authority,
    });
  }
  files.push(...zip, ...assets);
  problems.push(...check("personal", files, inventory, ""));
  const lock = JSON.parse(readFileSync("package-lock.json")).packages;
  const npm = [];
  for (const [dir, pkg] of Object.entries(lock)) {
    if (!dir) continue;
    const installed = existsSync(dir);
    const name = dir.split("node_modules/").at(-1);
    const meta = installed
      ? JSON.parse(readFileSync(dir + "/package.json"))
      : {};
    const notices = installed
      ? readdirSync(dir)
          .filter(
            (f) =>
              /license|copying|notice/i.test(f) &&
              lstatSync(dir + "/" + f).isFile(),
          )
          .map((file) => ({
            file,
            sha256: hash(readFileSync(dir + "/" + file)),
          }))
      : [];
    const terms = meta.license || pkg.license || "unverified";
    const noticeOwner = notices
      .map(
        (n) =>
          readFileSync(dir + "/" + n.file, "utf8").match(
            /Copyright[^\n]{1,160}/i,
          )?.[0],
      )
      .find(Boolean);
    const owner =
      meta.author?.name ||
      meta.author ||
      meta.contributors?.join(", ") ||
      noticeOwner ||
      null;
    npm.push({
      name,
      version: pkg.version,
      installed,
      source: pkg.resolved,
      integrity: pkg.integrity,
      terms,
      owner,
      ownerEvidence: noticeOwner || null,
      notices,
      change: "unmodified",
      usage: pkg.dev ? "build/test" : "web dependency",
      sourceOffer: meta.repository?.url || pkg.resolved,
      delivered: runtimeNames.has(name)
        ? "admin runtime"
        : "build / test or optional only",
    });
  }
  const go = execFileSync(
    "go",
    [
      "list",
      "-m",
      "-f",
      "{{if not .Main}}{{.Path}}|{{.Version}}|{{.Dir}}{{end}}",
      "all",
    ],
    { encoding: "utf8" },
  )
    .trim()
    .split("\n")
    .filter((s) => s && s.split("|")[2])
    .map((line) => {
      const [name, version, dir] = line.split("|");
      const text = readFileSync(dir + "/LICENSE", "utf8");
      return {
        name,
        version,
        source: "https://pkg.go.dev/" + name + "@" + version,
        terms: /MIT License/i.test(text)
          ? "MIT"
          : /Redistribution and use in source and binary forms/.test(text) &&
              /Neither the name/.test(text)
            ? "BSD-3-Clause"
            : "unverified",
        owner: text.match(/Copyright[^\n]*/)?.[0],
        notice: hash(text),
        sourceOffer:
          "https://proxy.golang.org/" + name + "/@v/" + version + ".zip",
        usage: "service",
        change: "unmodified",
      };
    });

  const moduleSums = readFileSync("go.sum", "utf8")
    .trim()
    .split("\n")
    .filter((s) => !s.includes("/go.mod "))
    .map((l) => l.split(" ").slice(0, 2).join("@"));
  for (const k of moduleSums)
    if (!go.some((g) => g.name + "@" + g.version === k))
      problems.push("unrecorded module " + k);
  const uiNotice = readFileSync("artifacts/NOTICE-ui.txt", "utf8");
  if (!runtime.length || runtimeNames.size !== runtime.length)
    problems.push("incomplete-runtime-inventory");
  for (const ui of runtime)
    if (
      !uiNotice.includes(ui.name + " " + ui.version + " · ") ||
      !uiNotice.includes(
        readFileSync("node_modules/" + ui.name + "/LICENSE", "utf8"),
      ) ||
      !npm.some(
        (n) =>
          n.name === ui.name &&
          n.version === ui.version &&
          n.notices.some((v) => v.sha256 === ui.sha256),
      )
    )
      problems.push("ui-notice:" + ui.name);
  if (npm.some((p) => p.name === "siyuan") || existsSync("node_modules/siyuan"))
    problems.push("undeclared SDK");
  const unresolved = [...npm, ...go]
    .filter(
      (p) =>
        p.installed !== false &&
        (!p.owner ||
          p.terms === "unverified" ||
          !p.sourceOffer ||
          !p.source ||
          (p.installed && (!p.integrity || !p.notices.length))),
    )
    .map((p) => p.name);
  const scope =
    process.argv.find((a) => a.startsWith("--scope="))?.slice(8) || "personal";
  const validScopes = [
    "personal",
    "source",
    "plugin",
    "service",
    "distribution",
    "store",
    "image-amd64",
    "image-arm64",
  ];
  if (!validScopes.includes(scope)) throw Error("unknown scope");
  const scopes = { personal: [...problems, ...unresolved] };
  if (scope !== "personal") {
    scopes[scope] = [...scopes.personal];
    try {
      execFileSync("python3", ["-B", "../ops/gate.py", scope], {
        stdio: "inherit",
      });
    } catch {
      scopes[scope].push("review-or-delivery-incomplete");
    }
  }
  const report = {
    scope,
    scopes,
    publicDistribution:
      scope === "distribution" && scopes[scope].length === 0
        ? "reviewed"
        : "not-approved-by-this-run",
    projectLicense: json("../review/rights.json").license,
    authorization: origin.authority,
    archive: hash(archive),
    inventory,
    npm,
    go,
    problems,
    unresolved,
  };
  mkdirSync("artifacts", { recursive: true });
  writeFileSync(
    "artifacts/inventory.json",
    JSON.stringify(report, null, 2) + "\n",
  );
  console.log(
    "Local inventory: " +
      files.length +
      " files / " +
      zip.length +
      " ZIP entries / " +
      (npm.length + go.length) +
      " dependency records",
  );
  console.log("Scope", scope, "open items", scopes[scope]);
  if (
    (scope !== "personal" && scopes[scope].length) ||
    problems.length ||
    (process.argv.includes("--strict") && scopes[scope].length)
  )
    process.exitCode = 1;
}
if (resolve(process.argv[1]) === fileURLToPath(import.meta.url)) audit();
