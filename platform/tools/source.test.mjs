import { test } from "node:test";
import assert from "node:assert/strict";
import { reduceSource, safeAsset, mark, valid } from "../plugin/src/source.ts";
test("explicit privacy and paths", () => {
  for (const path of [
    "assets/../test",
    "assets/%2e%2e%2ftest",
    "assets/%252f",
    "https://example.invalid/",
    "assets/x\\y",
  ])
    assert.throws(() => safeAsset(path));
  assert.equal(safeAsset("assets/asset.png?t=1"), "assets/asset.png");
  for (const k of ["private", "exclude", "draft"]) {
    assert.equal(mark({ ["custom-" + k]: "1" }), k);
    assert.throws(() => reduceSource("不可发送\n{: custom-" + k + '="1"}'));
  }
  assert(!valid("a' OR 1"));
  assert(valid("20261230150000-abcdefg"));
});
test("preserve lists, omit private metadata and queries", () => {
  const out = reduceSource(
    '- {: id="20261230150000-abcdefg"}[X] 示例\n\n{{select 不公开}}\n{: updated="1" memo="秘密"}',
  );
  assert.match(out.text, /\[X\] 示例/);
  assert(!out.text.includes("秘密"));
  assert(!out.text.includes("不公开"));
  assert(out.complex);
  assert.equal(out.blocks.length, 1);
});
