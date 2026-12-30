import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { check, classify } from "./audit.mjs";
const mock = (scope, extra = "") => {
  const files = ["source", "dependency", "font", "archive/readme"].map(
    (path) => ({ path, bytes: Buffer.from("sample" + extra) }),
  );
  const manifest = files.map((f) => ({
    path: f.path,
    source: "sample",
    version: "1",
    owner: "test",
    terms: "MIT",
    change: "none",
    notice: "attribution",
    sourceOffer: "local",
    usage: scope,
    sha256: createHash("sha256").update(f.bytes).digest("hex"),
  }));
  return [files, manifest];
};
for (const scope of ["personal", "source", "distribution"])
  test(scope + " manifest is bidirectional and complete", () => {
    const [files, rows] = mock(scope);
    assert.deepEqual(check(scope, files, rows, "MIT"), []);
    if (scope !== "personal") assert(check(scope, files, rows, "").length);
    for (const i of [0, 1, 2, 3]) {
      assert(check(scope, files, rows.toSpliced(i, 1), "MIT").length);
      assert(check(scope, files.toSpliced(i, 1), rows, "MIT").length);
    }
    for (const k of [
      "source",
      "owner",
      "terms",
      "notice",
      "change",
      "sourceOffer",
    ]) {
      const copy = structuredClone(rows);
      delete copy[2][k];
      assert(check(scope, files, copy, "MIT").length);
    }
    for (const extra of [
      "PRIVATE_NOTE",
      "SESSION",
      "AUTH",
      "ADDRESS",
      "ASSET",
      "BACKUP",
    ])
      assert(
        check(scope, ...mock(scope, " SYNTHETIC" + "_" + extra), "MIT").length,
      );
  });

test("unknown local material cannot inherit a default claim of originality", () => {
  const file = { path: "extra.ts", bytes: Buffer.from("sample") };
  const origin = {
    version: "test",
    custodian: "test workspace",
    authority: "private evaluation",
    notice: "no external release",
    files: {},
  };
  assert.throws(() => classify(file, origin), /Unregistered/);
  origin.files[file.path] = {};
  assert.throws(() => classify(file, origin), /provenance/);
  origin.files[file.path] = { record: "verified package", lockedHash: "wrong" };
  assert.throws(() => classify(file, origin), /Unreviewed/);
  origin.files[file.path] = { record: "explicit local record" };
  const row = classify(file, origin);
  assert.equal(row.copyrightHolder, null);
  assert(!row.terms.includes("original"));
});
