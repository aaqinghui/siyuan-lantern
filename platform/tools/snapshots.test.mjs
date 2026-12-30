import test from "node:test";
import assert from "node:assert/strict";
import {
  areaDigest,
  inspectAreas,
  freezeAreas,
  visibleCells,
} from "../plugin/src/snapshots.ts";
const id = (i) => "20261230120000-" + String(i).padStart(7, "0");
const embed =
  '<div data-type="NodeAttributeView" data-av-id="' +
  id(1) +
  '" data-av-type="table"></div>';
const md = embed + '\n{: id="' + id(2) + '"}';
function fixture() {
  const types = ["block", "text", "text", "url"];
  const columns = types.map((type, i) => ({
    id: id(10 + i),
    type,
    name: "列" + i,
    hidden: i === 2,
  }));
  const rows = [0, 1, 2].map((r) => ({
    id: id(100 + r),
    cells: types.map((type, i) => {
      const key = id(50 + r * 4 + i);
      return {
        id: key,
        valueType: type,
        value: {
          id: key,
          type,
          blockID: id(100 + r),
          keyID: columns[i].id,
          isDetached: r !== 2,
          [type]: { content: "独立" + r + i },
        },
      };
    }),
  }));
  const data = {
    id: id(1),
    viewID: id(3),
    viewType: "table",
    view: { id: id(3), rowCount: 3, columns, rows },
  };
  const source = {
    attrs: async () => ({}),
    api: async (path, scope) => {
      if (path === "block/getChildBlocks")
        return [{ id: id(2), type: "av", markdown: embed }];
      assert.equal(path, "av/renderAttributeView");
      assert.equal(scope.createIfNotExist, false);
      assert.equal(scope.deferHTTPTemplates, true);
      return data;
    },
  };
  return { source, data };
}
test("AV selection excludes hidden fields, URLs, unapproved rows and unsourced values", async () => {
  const { source, data } = fixture();
  const [area] = await inspectAreas(source, id(0), md);
  assert.equal(area.cells.length, 4);
  assert.equal(visibleCells(data).linked, 1);
  const selection = {
    checked: new Set([area.cells[0].id, area.cells.at(-1).id]),
    digest: await areaDigest(area),
    alternative: "",
  };
  const prefs = new Map([[area.key, selection]]);
  const frozen = await freezeAreas(source, id(0), md, prefs);
  assert.deepEqual(frozen.tables[0].Rows, [
    ["独立00", ""],
    ["", "独立11"],
  ]);
  assert(!JSON.stringify(frozen.tables).includes("独立10"));
  data.view.rows[1].cells[1].value.text.content = "已修改";
  await assert.rejects(freezeAreas(source, id(0), md, prefs), /单元格发生变化/);
  data.pendingHTTPTemplates = ["blocked"];
  const blocked = await freezeAreas(source, id(0), md, new Map());
  assert.equal(blocked.tables.length, 0);
  assert.match(blocked.text, /省略数据库表格/);
});
test("formula and graph use explicit alternatives, generic queries never execute", async () => {
  const raw =
    "$x^2 + y^2$\n\n~~~mermaid\nflowchart LR\n甲 --> 乙\n~~~\n\n{{select confidential from blocks}}";
  const source = {
    api: () => {
      throw Error("query executed");
    },
  };
  const areas = await inspectAreas(source, id(0), raw);
  assert.equal(areas.length, 3);
  const safe = await freezeAreas(source, id(0), raw, new Map());
  assert(!safe.text.includes("confidential") && !safe.text.includes("x²"));
  assert.equal(safe.warnings.length, 3);
  const prefs = new Map();
  for (const area of areas)
    if (area.suggestion)
      prefs.set(area.key, {
        digest: await areaDigest(area),
        checked: new Set(),
        alternative: area.suggestion,
      });
  const verified = await freezeAreas(source, id(0), raw, prefs);
  assert(
    verified.text.includes("x²") &&
      verified.text.includes("甲 → 乙") &&
      !verified.text.includes("confidential"),
  );
});
test("only a literal single-block query becomes a version-bound reference", async () => {
  const raw = "{{select * from blocks where id='" + id(4) + "' limit 1}}";
  const view = await freezeAreas({}, id(0), raw, new Map());
  assert.equal(view.text, "((" + id(4) + "))");
  const invalid = await freezeAreas(
    {},
    id(0),
    raw.replace("limit 1", "or 1=1"),
    new Map(),
  );
  assert(!invalid.text.includes(id(4)));
});

test("one edit keeps per-destination relation defaults and cannot silently downgrade an existing requirement", async () => {
  const { forDestination } = await import("../plugin/src/snapshots.ts");
  const raw = "正文 ((" + id(4) + "))";
  const [area] = await inspectAreas({}, id(1), raw);
  const prior = { previous: true, required: true, confirmed: false },
    optional = { previous: false, required: false, confirmed: false };
  const prefs = new Map([
    [
      area.key,
      {
        digest: await areaDigest(area),
        checked: new Set(),
        alternative: "",
        byTarget: new Map([
          ["site", prior],
          ["follow", optional],
        ]),
      },
    ],
  ]);
  const select = (target) => forDestination(prefs, target, new Set([id(1)]));
  assert(
    (await freezeAreas({}, id(1), raw, select("site"))).required.has(id(4)),
  );
  assert.equal(
    (await freezeAreas({}, id(1), raw, select("follow"))).required.size,
    0,
  );
  prior.required = false;
  assert.throws(() => select("site"), /逐处确认/);
  assert.equal(select("follow").get(area.key).relax, false);
  prior.confirmed = true;
  const approved = await freezeAreas({}, id(1), raw, select("site"));
  assert(approved.relax.has(id(4)) && !approved.required.has(id(4)));
  await assert.rejects(
    freezeAreas({}, id(1), raw.replace(id(4), id(7)), select("site")),
    /发生变化/,
  );
});

test("per-destination table and formula comparison replays only approved values, survives body edits and flags a changed cell", async () => {
  const { Source, hash } = await import("../plugin/src/source.ts");
  const { compareSource } = await import("../plugin/src/client.ts");
  const { restoreChoices, DynamicPending } =
    await import("../plugin/src/snapshots.ts");
  const { source: adapter, data } = fixture();
  const source = new Source(new AbortController().signal);
  let raw = "头段\n\n" + md + "\n\n$$\nx^2\n$$";
  source.api = adapter.api;
  source.attrs = adapter.attrs;
  source.raw = async () => raw;
  const d = {
    id: id(0),
    box: id(105),
    ancestors: [id(105)],
    title: "同一稿件",
    updated: "1",
    order: 1,
  };
  const target = async (column, note) => {
    const [table, formula] = await inspectAreas(source, d.id, raw);
    const prefs = new Map([
      [
        table.key,
        {
          digest: await areaDigest(table),
          checked: new Set([table.cells[column].id]),
          alternative: "",
        },
      ],
      [
        formula.key,
        {
          digest: await areaDigest(formula),
          checked: new Set(),
          alternative: note,
        },
      ],
    ]);
    const { page } = await source.collect(d, new Set(), prefs);
    return {
      Selections: page.Selections,
      Stamp: page.Stamp,
      BodyMark: await hash(page.Markdown),
      Title: page.Title,
      SourceTitleMark: page.SourceTitleMark,
    };
  };
  const a = await target(1, "平方说明甲"),
    b = await target(0, "平方说明乙");
  assert.notDeepEqual(a.Selections, b.Selections);
  assert(
    !JSON.stringify(a.Selections).includes("独立") &&
      !JSON.stringify(a.Selections).includes(id(1)),
  );
  const check = async (old) => {
    const { page } = await source.collect(d, new Set(), new Map(), [], old);
    return { page, diff: (await compareSource(old, page)).details };
  };
  for (let i = 0; i < 2; i++) {
    const x = await check(a),
      y = await check(b);
    assert.deepEqual(x.diff, []);
    assert.deepEqual(y.diff, []);
    assert(
      x.page.Markdown.includes("平方说明甲") &&
        !x.page.Markdown.includes("说明乙"),
    );
    assert(
      y.page.Markdown.includes("平方说明乙") &&
        !y.page.Markdown.includes("说明甲"),
    );
    assert.deepEqual(x.page.Tables[0].Rows, [["独立01"]]);
    assert.deepEqual(y.page.Tables[0].Rows, [["独立00"]]);
  }
  data.view.rows[0].cells[1].value.text.content = "单格新值";
  assert.deepEqual((await check(a)).diff, [
    "已选单元格或列名有变化，请重新审阅该处表格",
  ]);
  assert.deepEqual((await check(b)).diff, []);
  data.view.rows[0].cells[1].value.text.content = "独立01";
  raw = "只改了前置普通正文\n\n" + raw;
  for (const old of [a, b]) {
    const actual = await check(old);
    assert.deepEqual(actual.diff, ["正文有变化"]);
    assert.deepEqual(actual.page.Selections, old.Selections);
  }
  const savedBefore = JSON.stringify(a);
  data.view.columns[1].hidden = true;
  await assert.rejects(check(a), DynamicPending);
  const restored = await restoreChoices(
    await inspectAreas(source, d.id, raw),
    a,
  );
  assert(restored.unresolved && restored.prefs.size === 1);
  assert.equal(JSON.stringify(a), savedBefore);
  assert.deepEqual((await check(b)).diff, ["正文有变化"]);
  data.view.columns[1].hidden = false;
  raw = raw.replace("x^2", "x^3");
  await assert.rejects(check(a), DynamicPending);
  await assert.rejects(
    check({ ...b, LegacySource: true, Selections: [] }),
    DynamicPending,
  );
  await assert.rejects(check({ DynamicUnknown: true }), DynamicPending);
});
test("the plugin checks the 2000/2001 selection boundary before requesting materials", async () => {
  const { validateMemberCount } = await import("../plugin/src/source.ts");
  assert.doesNotThrow(() => validateMemberCount(2000));
  assert.throws(() => validateMemberCount(2001), /2,000/);
  assert.throws(() => validateMemberCount(0), /没有可发布/);
});
