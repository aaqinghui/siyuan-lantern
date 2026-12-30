import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { unzipSync, strFromU8 } from "fflate";
const archive = await readFile("package.zip"),
  entries = [],
  files = unzipSync(new Uint8Array(archive), {
    filter(info) {
      entries.push(info.name);
      return true;
    },
  });
const names = [
  "README.md",
  "i18n/en.json",
  "i18n/zh-CN.json",
  "index.css",
  "index.js",
  "plugin.json",
];
assert.deepEqual(entries.sort(), names);
const dir = archive.length - 22;
assert.equal(archive.readUInt32LE(dir), 0x06054b50);
assert.equal(archive.readUInt16LE(dir + 10), 6);
let offset = archive.readUInt32LE(dir + 16);
const central = [];
while (offset < dir) {
  assert.equal(archive.readUInt32LE(offset), 0x02014b50);
  assert.equal((archive.readUInt32LE(offset + 38) >>> 16) & 0o170000, 0o100000);
  const len = archive.readUInt16LE(offset + 28);
  central.push(archive.subarray(offset + 46, offset + 46 + len).toString());
  offset +=
    46 +
    len +
    archive.readUInt16LE(offset + 30) +
    archive.readUInt16LE(offset + 32);
}
assert.deepEqual(central.sort(), names);
for (const n of names) {
  assert(files[n].length > 0);
  assert.deepEqual(Buffer.from(files[n]), await readFile("dist/plugin/" + n));
}
const m = JSON.parse(strFromU8(files["plugin.json"])),
  pkg = JSON.parse(await readFile("package.json"));
for (const k of ["name", "version"]) assert.equal(m[k], pkg[k]);
assert.equal(m.url, "https://github.com/aaqinghui/siyuan-lantern");
assert.equal(m.name, "siyuan-lantern");
assert.equal(m.author, "aaqinghui");
assert.equal(pkg.author, m.author);
assert.equal(pkg.license, "MIT");
const license = await readFile("../LICENSE", "utf8");
assert(license.startsWith("MIT License\n\nCopyright (c) 2026 aaqinghui\n"));
assert.equal(
  strFromU8(files["README.md"]),
  (await readFile("plugin/README.md", "utf8")) + "\n\n## 许可\n\n" + license,
);
assert.deepEqual(
  Buffer.from(files["plugin.json"]),
  await readFile("plugin/plugin.json"),
);
assert.equal(
  pkg.version,
  JSON.parse(await readFile("package-lock.json")).packages[""].version,
);
assert.deepEqual(m.frontends, ["desktop"]);
assert.deepEqual(m.backends, ["darwin", "linux"]);
assert(m.disabledInPublish && !m.kernels);
assert.equal(m.minAppVersion, "3.8.12");
assert.equal(m.readme.default, "README.md");
for (const n of names.filter((n) => n.startsWith("i18n/")))
  assert.deepEqual(Object.keys(JSON.parse(strFromU8(files[n]))), ["publish"]);
const js = strFromU8(files["index.js"]);
assert.deepEqual(
  [
    ...new Set(
      [...js.matchAll(/require\(["']([^"']+)["']\)/g)].map((m) => m[1]),
    ),
  ],
  ["siyuan"],
);
assert(js.includes("X-Lantern-Contract"));
for (const key of [
  "capabilities",
  "reserveCreate",
  "filetree/createDocByParent",
  "filetree/getDocPaths",
  "file/readDir",
  "notebook/getNotebookConf",
  "delete-witness",
  "guardrefs",
  "Selections",
  "DynamicUnknown",
  "已沿用本处原选择",
  "动态内容待核",
  "RequiredRefs",
  "RelaxRefs",
  "BodyMark",
  "SourceTitleMark",
  "PreviousFiles",
  "FileChanges",
  "av/renderAttributeView",
])
  assert(js.includes(key));
assert(!js.includes("filetree/removeDoc") && !js.includes("filetree/moveDocs"));
assert.doesNotMatch(js, /sourceMappingURL|require\(["'](?:fs|electron|node:)/);
console.log(
  "Verified",
  names.length,
  "regular files, manifest, locale keys, CommonJS external. SHA-256",
  createHash("sha256").update(archive).digest("hex"),
);
