import type { Row, Source } from "./source.ts";
import { ensure, hash, valid } from "./source.ts";

export type FrozenTable = {
  Columns: string[];
  Rows: string[][];
  Evidence: string;
};
type Cell = {
  id: string;
  field: string;
  heading: string;
  item: string;
  value: string;
};
export type DynamicSelection = {
  Key: string;
  Kind: string;
  Cells?: string[];
  Evidence?: string;
  Alternative?: string;
};
export class DynamicPending extends Error {
  constructor() {
    super(
      "动态内容待核。原选格或说明无法复原，请逐处重新审阅。线上选择保持不变。",
    );
  }
}
export type Area = {
  identity?: string;
  kind: "table" | "formula" | "diagram" | "query" | "reference" | "other";
  label: string;
  key: string;
  start: number;
  end: number;
  detail: string;
  source?: string;
  cells?: Cell[];
  suggestion?: string;
};
export type Dependency = {
  previous: boolean;
  required: boolean;
  confirmed: boolean;
};
export type Choice = {
  digest: string;
  checked: Set<string>;
  alternative: string;
  required?: boolean;
  relax?: boolean;
  byTarget?: Map<string, Dependency>;
  choices?: Map<string, Choice>;
  edited?: boolean;
};
export type Preferences = Map<string, Choice>;
// Resolve each destination separately. A multi-target form may contain
// different policies for the same SiYuan block.
export function forDestination(
  prefs: Preferences,
  target: string,
  selected: Set<string>,
) {
  const result: Preferences = new Map();
  for (const [key, choice] of prefs) {
    if (!selected.has(key.split("/")[0])) continue;
    const scoped = choice.choices?.get(target);
    if (scoped) {
      result.set(key, scoped);
      continue;
    }
    const status = choice.byTarget?.get(target);
    if (!status) {
      result.set(key, choice);
      continue;
    }
    const relax = status.previous && !status.required;
    ensure(
      !relax || status.confirmed,
      "请逐处确认将必要依赖降为普通引用，或保留原设置。",
    );
    result.set(key, { ...choice, required: status.required, relax });
  }
  return result;
}

const allowedScalar = (value: string) =>
  value.length <= 240 &&
  !/[\x00-\x1f<>]|\d{14}-[a-z0-9]{7}|siyuan:|assets\/|(?:javascript|file):|custom-(?:private|exclude|draft)|\{\{|\[\[|\(\(/i.test(
    value,
  );

function scalar(v: Row): string | undefined {
  let value: unknown;
  switch (v.type) {
    case "block":
      if (
        v.isDetached !== true ||
        v.block?.id ||
        v.block?.rich ||
        v.block?.richBlockDOM
      )
        return;
      value = v.block?.content;
      break;
    case "text":
      if (v.text?.rich || v.text?.richBlockDOM) return;
      value = v.text?.content;
      break;
    case "number":
      if (v.number?.isNotEmpty && Number.isFinite(v.number?.content))
        value = String(v.number.content);
      break;
    case "checkbox":
      if (typeof v.checkbox?.checked === "boolean")
        value = v.checkbox.checked ? "是" : "否";
      break;
    case "select":
    case "mSelect":
      if (
        Array.isArray(v.mSelect) &&
        v.mSelect.every((a: Row) => typeof a.content === "string")
      )
        value = v.mSelect.map((a: Row) => a.content).join("、");
      break;
  }
  if (typeof value === "string" && value.trim() && allowedScalar(value))
    return value;
}
export function visibleCells(data: Row) {
  const v = data.view;
  ensure(
    data.viewType === "table" &&
      !data.isMirror &&
      valid(data.viewID) &&
      v?.id === data.viewID &&
      Array.isArray(v.columns) &&
      Array.isArray(v.rows) &&
      !v.group &&
      !v.nested &&
      !data.pendingHTTPTemplates?.length,
  );
  ensure(
    v.rows.length <= 50 &&
      v.columns.length <= 100 &&
      v.columns.every((x: Row) => !x.template && x.type !== "template"),
  );
  const cols = new Map<string, Row>();
  for (const c of v.columns) {
    ensure(valid(c.id) && !cols.has(c.id));
    cols.set(c.id, c);
  }
  const cells: Cell[] = [],
    seen = new Set<string>();
  let linked = 0;
  for (const row of v.rows) {
    ensure(valid(row.id) && Array.isArray(row.cells));
    const primary = row.cells.filter((c: Row) => c.value?.type === "block");
    if (
      primary.length !== 1 ||
      primary[0].value.isDetached !== true ||
      primary[0].value.block?.id
    ) {
      linked++;
      continue;
    }
    for (const c of row.cells) {
      const val = c.value,
        col = cols.get(val?.keyID);
      if (
        !col ||
        col.hidden !== false ||
        !allowedScalar(col.name || "") ||
        !col.name ||
        col.type !== val.type ||
        val.blockID !== row.id ||
        val.type !== c.valueType ||
        !valid(c.id) ||
        val.id !== c.id
      )
        continue;
      const value = scalar(val);
      if (value == null) continue;
      const id = row.id + "/" + col.id;
      ensure(!seen.has(id));
      seen.add(id);
      cells.push({ id, item: row.id, field: col.id, heading: col.name, value });
    }
  }
  ensure(cells.length <= 600);
  return { cells, linked, partial: v.rowCount > v.rows.length };
}
const syntax =
  /<div\b[^>]*data-type=["']NodeAttributeView["'][^>]*>[\s\S]*?<\/div>|\(\(\d{14}-[a-z0-9]{7}(?:\s+[^)\n]*)?\)\)|\{\{[\s\S]*?\}\}|\$\$[\s\S]*?\$\$|\$[^$\n]+\$|^(?:~~~|```)(?:mermaid|flowchart|echarts|plantuml|mindmap|graphviz)\b[^\n]*[\s\S]*?^(?:~~~|```)[ \t]*$/gim;

export async function inspectAreas(
  source: Source,
  id: string,
  raw: string,
): Promise<Area[]> {
  const areas: Area[] = [];
  let children: Row[] | undefined;
  for (const match of raw.matchAll(syntax)) {
    ensure(areas.length < 64, "本篇复杂块超过 64 个，请缩小范围。");
    const token = match[0],
      index = areas.length;
    const area: Area = {
      kind: "other",
      key: id + "/" + index,
      label: "扩展内容",
      start: match.index,
      end: match.index + token.length,
      detail: "默认省略，未读取外部数据。",
    };
    if (token.startsWith("<")) {
      area.kind = "table";
      area.label = "数据库表格";
      try {
        const av = token.match(/data-av-id=["'](\d{14}-[a-z0-9]{7})["']/i)?.[1];
        const block = raw
          .slice(area.end)
          .match(/^\s*\{:\s+[^}]*?\bid="(\d{14}-[a-z0-9]{7})"/)?.[1];
        ensure(av && block && valid(av) && valid(block));
        children ??= await source.api("block/getChildBlocks", { id });
        ensure(
          Array.isArray(children) &&
            children.some(
              (c) => c.id === block && c.type === "av" && c.markdown === token,
            ),
        );
        const attrs = await source.attrs(block);
        ensure(
          !["custom-private", "custom-exclude", "custom-draft"].some(
            (k) => attrs[k] && !["false", "0", "off", "no"].includes(attrs[k]),
          ),
        );
        // No arbitrary database queries or templates. Bind only the verified carrier block.
        const response = await source.api("av/renderAttributeView", {
          id: av,
          blockID: block,
          page: 1,
          pageSize: 50,
          createIfNotExist: false,
          deferHTTPTemplates: true,
          automaticRefresh: true,
        });
        ensure(response.id === av);
        const { cells, linked, partial } = visibleCells(response);
        area.cells = cells;
        area.source = await hash(
          JSON.stringify([id, av, block, response.viewID]),
        );
        area.detail =
          "仅可勾选本页独立行的可见静态值。未选单元格、隐藏列及其他字段不发送。" +
          (linked ? "已省略 " + linked + " 条绑定行。" : "") +
          (partial ? "只读取前 50 行，其余已省略。" : "") +
          (!cells.length ? "没有可安全展示的单元格。" : "");
      } catch {
        area.detail =
          "省略此视图。载体、授权或静态值无法核清，或含模板、分组及嵌套内容。";
      }
    } else if (token.startsWith("((")) {
      area.kind = "reference";
      area.label = "块引用";
      area.source = token.slice(2, 24);
      area.detail =
        "仅展示此去向已批准的目标版本。未选为必要依赖时，目标失效只显示「未公开引用」。";
    } else if (token.startsWith("{{")) {
      area.kind = "query";
      area.label = "嵌入查询";
      const block = token.match(
        /^\{\{\s*select\s+\*\s+from\s+blocks\s+where\s+id\s*=\s*['"](\d{14}-[a-z0-9]{7})['"]\s*(?:limit\s+1)?\s*;?\s*\}\}$/i,
      )?.[1];
      if (block) {
        area.source = block;
        area.detail =
          "仅按同处已批准的块引用展示。没有匹配版本时显示未公开引用。不会执行查询。";
      } else
        area.detail = "省略查询结果。不会执行笔记中的语句，可改用公开说明。";
    } else if (token.startsWith("$")) {
      area.kind = "formula";
      area.label = "公式";
      const formula = token.replace(/^\$+|\$+$/g, "").trim();
      if (
        /^[\d A-Za-z+\-*/=().^_]{1,100}$/.test(formula) &&
        allowedScalar(formula)
      ) {
        area.suggestion = formula.replace(/\^2\b/g, "²").replace(/\^3\b/g, "³");
      }
      area.detail = "默认不展示原式。可核对后采用可读文字或自行输入说明。";
    } else {
      area.kind = "diagram";
      area.label = "图表";
      const lines = token
        .split("\n")
        .slice(1, -1)
        .map((s) => s.trim())
        .filter(Boolean);
      if (
        lines.length > 1 &&
        lines.length < 12 &&
        /^(flowchart|graph) (?:LR|TD|TB)$/.test(lines[0]) &&
        lines
          .slice(1)
          .every((l) => /^[\p{L}\d ]+\s*-->\s*[\p{L}\d ]+$/u.test(l))
      ) {
        area.suggestion = lines
          .slice(1)
          .map((line) => line.replace("-->", "→"))
          .join("，");
      }
      area.detail = "默认省略图表源码。可将流程核对成文字，不会执行脚本。";
    }
    // A text offset is not an identity. An ordinary paragraph inserted
    // above an expression must not discard its approved explanation.
    if (area.kind === "table") {
      if (area.source) area.identity = area.source;
    } else if (
      area.kind !== "reference" &&
      !(area.kind === "query" && area.source)
    ) {
      area.identity = await hash(JSON.stringify([id, area.kind, token]));
    }
    areas.push(area);
  }
  // Duplicate expressions have an occurrence number scoped by multiplicity.
  // If another copy is inserted or removed, do not guess which one to restore.
  const groups = new Map<string, Area[]>();
  for (const area of areas) {
    if (!area.identity) continue;
    const list = groups.get(area.identity) || [];
    list.push(area);
    groups.set(area.identity, list);
  }
  for (const [key, list] of groups)
    if (list.length > 1)
      for (const [i, area] of list.entries())
        area.identity = await hash(JSON.stringify([key, list.length, i]));
  return areas;
}
export async function areaDigest(area: Area) {
  return hash(
    JSON.stringify([
      area.identity,
      area.source,
      area.cells,
      area.suggestion,
      area.kind,
      area.start,
      area.end,
    ]),
  );
}
const cellMark = (area: Area, cell: Cell) =>
  hash(JSON.stringify([area.identity, cell.id]));
export async function restoreChoices(areas: Area[], previous?: Row) {
  const prefs: Preferences = new Map();
  let unresolved =
    !!previous?.DynamicUnknown ||
    (!!previous?.LegacySource &&
      areas.some(
        (a) => a.kind !== "reference" && !(a.kind === "query" && a.source),
      ));
  const saved: DynamicSelection[] = previous?.Selections || [];
  for (const prior of saved) {
    const area = areas.find(
      (a) => a.identity === prior.Key && a.kind === prior.Kind,
    );
    if (!area || prefs.has(area.key)) {
      unresolved = true;
      continue;
    }
    const choice: Choice = {
      digest: await areaDigest(area),
      checked: new Set(),
      alternative: "",
    };
    if (prior.Kind === "table") {
      const cells = area.cells || [];
      const keys = new Map(
        await Promise.all(
          cells.map(async (c) => [await cellMark(area, c), c.id] as const),
        ),
      );
      const chosen = prior.Cells || [];
      if (
        !chosen.length ||
        chosen.some((k) => !keys.has(k)) ||
        new Set(chosen).size !== chosen.length
      ) {
        unresolved = true;
        continue;
      }
      for (const key of chosen) choice.checked.add(keys.get(key)!);
    } else if (prior.Alternative && allowedScalar(prior.Alternative)) {
      choice.alternative = prior.Alternative;
    } else {
      unresolved = true;
      continue;
    }
    prefs.set(area.key, choice);
  }
  return { prefs, unresolved };
}

export async function freezeAreas(
  source: Source,
  id: string,
  raw: string,
  prefs: Preferences,
  previous?: Row,
) {
  const selections: DynamicSelection[] = [];
  const required = new Set<string>(),
    relax = new Set<string>();
  const tables: FrozenTable[] = [],
    warnings: string[] = [];
  const areas = await inspectAreas(source, id, raw);
  if (previous) {
    const restored = await restoreChoices(areas, previous);
    if (restored.unresolved) throw new DynamicPending();
    prefs = restored.prefs;
  }
  let at = 0,
    text = "";
  for (const area of areas) {
    text += raw.slice(at, area.start);
    at = area.end;
    const selected = prefs.get(area.key);
    let approved = false;
    if (
      selected &&
      (selected.checked.size ||
        selected.alternative ||
        selected.required ||
        selected.relax ||
        selected.byTarget?.size)
    ) {
      ensure(
        (await areaDigest(area)) === selected.digest,
        "动态区域或单元格发生变化。已停止发送，请重新核对选项和预览。",
      );
      if (area.kind === "table" && selected.checked.size) {
        const cells =
          area.cells?.filter((c) => selected.checked.has(c.id)) || [];
        ensure(
          cells.length === selected.checked.size && area.source,
          "所选单元格无法复核。",
        );
        const cols = [...new Set(cells.map((c) => c.field))],
          rows = [...new Set(cells.map((c) => c.item))];
        ensure(
          cols.length <= 24 && rows.length <= 50,
          "每表最多选择 24 列、50 行。",
        );
        const table: FrozenTable = {
          Columns: cols.map((k) => cells.find((c) => c.field === k)!.heading),
          Rows: rows.map((r) =>
            cols.map(
              (k) =>
                cells.find((c) => c.item === r && c.field === k)?.value ?? "",
            ),
          ),
          Evidence: await hash(JSON.stringify([area.source, cells])),
        };
        text += "\n\n[[table:" + tables.length + "]]\n\n";
        ensure(area.identity);
        selections.push({
          Key: area.identity,
          Kind: "table",
          Cells: (
            await Promise.all(cells.map((c) => cellMark(area, c)))
          ).sort(),
          Evidence: table.Evidence,
        });
        tables.push(table);
        approved = true;
      } else if (selected.alternative) {
        const v = selected.alternative.trim();
        ensure(
          v && allowedScalar(v) && !/[*~\x60$\\|#\[\]]/.test(v),
          "请使用无链接、无标记的简短公开说明。",
        );
        ensure(area.identity);
        selections.push({
          Key: area.identity,
          Kind: area.kind,
          Alternative: v,
        });
        text += "〔" + area.label + " · " + v + "〕";
        approved = true;
      }
    }
    if (
      !approved &&
      (area.kind === "query" || area.kind === "reference") &&
      area.source
    ) {
      if (selected?.required) required.add(area.source);
      if (selected?.relax) relax.add(area.source);
      ensure(
        !(required.has(area.source) && relax.has(area.source)),
        "同一目标的必要依赖设置不一致，请重新核对。",
      );
      text += "((" + area.source + "))";
      approved = true;
    }
    if (!approved) {
      warnings.push(area.label + "已省略");
      text += "〔已省略" + area.label + "〕";
    }
  }
  for (const k of prefs.keys())
    if (k.startsWith(id + "/") && !areas.some((a) => a.key === k))
      throw Error("动态区域结构已变化，请重新预览。");
  return {
    text: text + raw.slice(at),
    tables,
    selections,
    required,
    relax,
    warnings,
    complex: areas.length > 0,
  };
}
