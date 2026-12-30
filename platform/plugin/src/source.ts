import {
  freezeAreas,
  type FrozenTable,
  type DynamicSelection,
  type Preferences,
} from "./snapshots.ts";
export type Row = Record<string, any>;
export type FilePart = {
  Name: string;
  Hash: string;
  Size: number;
  content: Uint8Array;
};
export type Page = {
  Snippets: Record<string, string>;
  Tables: FrozenTable[];
  Source: string;
  Title: string;
  TitleFixed?: boolean;
  Selections?: DynamicSelection[];
  SourceTitleMark?: string;
  SourceOrderMark?: string;
  RelaxRefs?: string[];
  Edits?: string[];
  ReviewStamp?: string;
  Markdown: string;
  Ancestors: string[];
  Parent: string;
  Alias: string;
  Summary: string;
  Order: number;
  Cover: string;
  Tags: string[];
  Blocks: string[];
  Refs: Row[];
  Files: FilePart[];
  Stamp: string;
};
export type Picked = { id: string; box: string; kind: string };
export type Local = {
  id: string;
  box: string;
  ancestors: string[];
  title: string;
  revision: string;
  created: string;
  updated: string;
  order: number;
  sourceSort?: number;
};
export const valid = (v: string) => /^\d{14}-[a-z0-9]{7}$/.test(v);
export const hash = async (input: Uint8Array | string) =>
  Array.from(
    new Uint8Array(
      await crypto.subtle.digest(
        "SHA-256",
        new Uint8Array(
          typeof input === "string" ? new TextEncoder().encode(input) : input,
        ),
      ),
    ),
  )
    .map((x) => x.toString(16).padStart(2, "0"))
    .join("");
export function ensure(
  v: unknown,
  msg = "来源待核实，请确认笔记本已打开且完成保存。",
): asserts v {
  if (!v) throw Error(msg);
}
export function validateMemberCount(count: number) {
  ensure(
    Number.isSafeInteger(count) && count > 0,
    "没有可发布成员，无法创建空链接。",
  );
  ensure(
    count <= 2000,
    "本次勾选 " +
      count +
      " 篇，超过 2,000 篇提交上限。请先取消部分勾选或按子树分批。",
  );
}
export function mark(a: Row) {
  const on = (k: string) =>
    !!a[k] && !["0", "false", "no", "off"].includes(String(a[k]).toLowerCase());
  return on("custom-draft")
    ? "draft"
    : on("custom-exclude")
      ? "exclude"
      : on("custom-private")
        ? "private"
        : "clear";
}
export function safeAsset(path: string) {
  const decoded = decodeURIComponent(path.split("?")[0]!);
  ensure(
    /^assets\/[^\/\\:%?#\x00-\x1f]+$/.test(decoded) && !decoded.includes(".."),
    "仅允许全局 assets 目录中的单个文件。",
  );
  return decoded;
}
export function reduceSource(raw: string) {
  // An IAL can belong to a whole container. Without a reliable boundary, refuse the page.
  ensure(!/\[\[(?:ref|file):/i.test(raw), "原文含保留的资源标记，请改写。");
  const blocks: string[] = [];
  let complex = false;
  const text = raw
    .replace(/\{:\s+([^{}\n]*)\}/g, (_, attrs: string) => {
      ensure(
        !/custom-(?:private|draft|exclude)\s*=\s*"(?!0"|false"|off"|no"|")/i.test(
          attrs,
        ),
        "检测到私密块或草稿。请移除私密内容后单独核对。",
      );
      const id = attrs.match(/(?:^|\s)id="(\d{14}-[a-z0-9]{7})"/)?.[1];
      if (id) blocks.push(id);
      return "";
    })
    .replace(/\{\{[\s\S]*?\}\}/g, () => {
      complex = true;
      return "〔已省略查询或嵌入〕";
    })
    .replace(
      /<div\b[^>]*data-type=["']NodeAttributeView["'][^>]*>[\s\S]*?<\/div>/gi,
      () => {
        complex = true;
        return "〔已省略动态表格〕";
      },
    )
    .replace(/==[^=\n]*==\s*<sup>[\s\S]*?<\/sup>/g, () => {
      complex = true;
      return "〔已省略批注〕";
    })
    .replace(/<!--[\s\S]*?-->/g, () => {
      complex = true;
      return "";
    })
    .replace(
      /^\s*(?:~~~|```)(?:mermaid|flowchart|echarts|plantuml|mindmap|graphviz)[^\n]*[\s\S]*?^(?:~~~|```)\s*$/gm,
      () => {
        complex = true;
        return "〔图表已省略，请补充说明〕";
      },
    )
    .replace(/\$\$[\s\S]*?\$\$|\$[^$\n]+\$/g, () => {
      complex = true;
      return "〔公式已省略，请补充说明〕";
    })
    .replace(
      /<(?:(?:audio|video|iframe)\b[^>]*>[\s\S]*?<\/(?:audio|video|iframe)|img\b[^>]*)>/gi,
      () => {
        complex = true;
        return "〔已省略嵌入媒体〕";
      },
    )
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  ensure(
    !/\{:\s|\{\{|custom-private|custom-draft|custom-exclude|<script\b|<span\b|<div\b/i.test(
      text,
    ),
    "包含未能安全分离的属性、批注或扩展，请先核对并简化原稿。",
  );
  return { text, blocks, complex };
}
export class Source {
  signal: AbortSignal;
  constructor(signal: AbortSignal) {
    this.signal = signal;
  }
  async request(path: string, body: Row) {
    const res = await fetch("/api/" + path, {
      method: "POST",
      credentials: "same-origin",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.any([this.signal, AbortSignal.timeout(18000)]),
    });
    ensure(res.status === 200);
    return res;
  }
  async api(path: string, body: Row = {}) {
    const out = await (await this.request(path, body)).json();
    ensure(out.code === 0 && out.data != null && !out.truncated);
    return out.data;
  }
  async books() {
    const v = await this.api("system/version");
    ensure(
      /^3\.(?:8\.(?:1[2-9]|[2-9]\d)|9\.\d+)$/.test(v),
      "当前思源版本尚未验证，已停止采集。可在后台管理既有内容。",
    );
    const books = (await this.api("notebook/lsNotebooks")).notebooks;
    ensure(Array.isArray(books));
    return books.filter(
      (a: Row) => valid(a.id) && !a.closed && (!a.encrypted || a.unlocked),
    ) as Row[];
  }
  async sql(stmt: string) {
    const rows = await this.api("query/sql", { stmt, mode: "readonly" });
    ensure(Array.isArray(rows));
    return rows as Row[];
  }
  async locate(id: string) {
    ensure(valid(id));
    const rows = await this.sql(
      "SELECT box, root_id FROM blocks WHERE id='" + id + "' LIMIT 2",
    );
    ensure(rows.length === 1 && valid(rows[0].box) && valid(rows[0].root_id));
    return rows[0];
  }
  async tree(box: string, root?: string, descendants = false) {
    ensure(valid(box));
    let predicate = "";
    if (root) {
      ensure(valid(root));
      const result = await this.api("filetree/getDocPaths", {
        notebook: box,
        ids: [root],
      });
      const doc = result.documents?.[0];
      ensure(
        result.documents?.length === 1 &&
          result.missingIDs?.length === 0 &&
          doc?.id === root &&
          doc.notebook === box &&
          Array.isArray(doc.segments),
      );
      const nodes: string[] = doc.segments.map((x: Row) => x.id);
      ensure(
        nodes.length > 0 &&
          nodes.length <= 128 &&
          nodes.at(-1) === root &&
          nodes.every(valid) &&
          new Set(nodes).size === nodes.length,
      );
      const prefix = "/" + nodes.join("/") + "/";
      ensure(doc.path === prefix.slice(0, -1) + ".sy");
      predicate =
        " AND (id IN ('" +
        nodes.join("','") +
        "')" +
        (descendants
          ? " OR substr(path,1," + prefix.length + ")='" + prefix + "'"
          : "") +
        ")";
    }
    const count = async () =>
      Number(
        (
          await this.sql(
            "SELECT count(*) AS total FROM blocks WHERE type='d' AND box='" +
              box +
              "'" +
              predicate,
          )
        )[0].total,
      );
    const total = await count();
    ensure(
      Number.isSafeInteger(total) && total > 0,
      "范围为空或索引待核，请确认笔记本已打开。",
    );
    const list: Local[] = [];
    let after = "";
    while (list.length < total) {
      const rows = await this.sql(
        "SELECT id,box,path,created,updated,sort FROM blocks WHERE type='d' AND box='" +
          box +
          "'" +
          predicate +
          " AND id>'" +
          after +
          "' ORDER BY id LIMIT 100",
      );
      ensure(rows.length && rows.length <= 100);
      for (const row of rows) {
        ensure(row.box === box && valid(row.id) && row.id > after);
        after = row.id;
      }
      const paths = await this.api("filetree/getDocPaths", {
        notebook: box,
        ids: rows.map((r) => r.id),
      });
      ensure(
        paths.missingIDs?.length === 0 &&
          paths.documents?.length === rows.length,
      );
      for (let i = 0; i < rows.length; i++) {
        const row = rows[i],
          d = paths.documents[i];
        ensure(
          d.id === row.id &&
            d.notebook === box &&
            d.path === row.path &&
            d.revision &&
            typeof d.title?.text === "string",
        );
        const chain = d.segments.map((a: Row) => a.id);
        ensure(
          chain.length &&
            chain.pop() === d.id &&
            chain.every(valid) &&
            new Set(chain).size === chain.length,
        );
        list.push({
          id: d.id,
          box,
          title: d.title.text,
          ancestors: [box, ...chain],
          revision: d.revision,
          order: row.sort,
          sourceSort: row.sort,
          created: row.created,
          updated: row.updated,
        });
      }
    }
    ensure(list.length === total && (await count()) === total);
    const byId = new Map(list.map((r) => [r.id, r]));
    if (root) ensure(byId.has(root), "原文档位置已变化，请重新核对。");
    for (const d of list)
      for (const [idx, id] of d.ancestors.slice(1).entries())
        ensure(
          byId.get(id)?.ancestors.join("/") ===
            d.ancestors.slice(0, idx + 1).join("/"),
        );
    list.sort((a, b) => a.order - b.order || a.id.localeCompare(b.id));
    const ordered: Local[] = [];
    const children = new Map<string, Local[]>();
    for (const row of list) {
      const key = row.ancestors.at(-1)!;
      if (!children.has(key)) children.set(key, []);
      children.get(key)!.push(row);
    }
    const walk = (key: string) => {
      for (const r of children.get(key) || []) {
        r.order = ordered.length;
        ordered.push(r);
        walk(r.id);
      }
    };
    walk(box);
    ensure(ordered.length === total);
    return ordered;
  }
  async attrs(id: string) {
    ensure(valid(id));
    const a = await this.api("attr/getBlockAttrs", { id });
    ensure(a.id === id);
    return a;
  }
  async raw(id: string) {
    ensure(valid(id));
    const k = await this.api("block/getBlockKramdown", { id });
    ensure(k.id === id && typeof k.kramdown === "string");
    return k.kramdown as string;
  }
  async file(path: string): Promise<FilePart> {
    const asset = safeAsset(path),
      res = await this.request("file/getFile", { path: "/data/" + asset });
    ensure(Number(res.headers.get("Content-Length") || 0) <= 64 * 1024 * 1024);
    const content = new Uint8Array(await res.arrayBuffer());
    ensure(
      content.length && content.length <= 64 * 1024 * 1024,
      "文件为空或超过 64 MiB。",
    );
    return {
      Name: asset
        .slice(7)
        .replace(/-?\d{14}-[a-z0-9]{7}(?=\.)/, "")
        .replace(/^\./, "附件."),
      Size: content.length,
      Hash: await hash(content),
      content,
    };
  }
  async collect(
    doc: Local,
    selected: Set<string>,
    preferences: Preferences = new Map(),
    requiredRefs: string[] = [],
    previous?: Row,
  ) {
    const attr = await this.attrs(doc.id);
    ensure(mark(attr) === "clear", "本篇存在草稿、排除或私密限制。");
    const raw = await this.raw(doc.id);
    ensure(
      !/\[\[(?:table|ref|file):/i.test(raw),
      "正文含保留的资源标记，请改写。",
    );
    const frozen = await freezeAreas(this, doc.id, raw, preferences, previous);
    const { text, blocks, complex } = reduceSource(frozen.text);
    const warnings = new Set(frozen.warnings);
    if (complex) warnings.add("批注、注释或嵌入内容已省略");
    const files: FilePart[] = [],
      refs: Row[] = [];
    let markdown = "",
      at = 0;
    const re =
      /!?\[([^\]\n]*)\]\((?:<([^>]+)>|([^)\s]+))(?:\s+"[^"]*")?\)|\(\((\d{14}-[a-z0-9]{7})(?:\s+[^)]*)?\)\)/g;
    for (const m of text.matchAll(re)) {
      markdown += text.slice(at, m.index);
      at = m.index + m[0].length;
      const u = m[2] || m[3] || "",
        ref = m[4] || u.match(/^siyuan:\/\/blocks\/(\d{14}-[a-z0-9]{7})/)?.[1];
      if (ref) {
        const keep =
          requiredRefs.length > 0 &&
          requiredRefs.includes(await hash("relation:" + ref)) &&
          !frozen.relax.has(ref);
        let root = ref;
        try {
          root = (await this.locate(ref)).root_id;
        } catch {
          ensure(
            !keep && !frozen.required.has(ref) && !frozen.relax.has(ref),
            "必要依赖无法定位，请回到审阅区核对引用。",
          );
          warnings.add("引用无法定位，已改为未公开引用");
          markdown += "未公开引用";
          continue;
        }
        // Only opaque IDs travel with a reference. Its title and anchor text never do.
        markdown += "[[ref:" + refs.length + "]]";
        refs.push({
          Source: root,
          Block: root === ref ? "" : ref,
          Required: keep || frozen.required.has(ref),
        });
      } else if (u.startsWith("assets/")) {
        const f = await this.file(u);
        markdown += "[[file:" + files.length + "]]";
        files.push(f);
      } else if (/^https:\/\//.test(u) && !m[0].startsWith("!")) {
        markdown += m[0];
      } else {
        warnings.add("外部或未知资源已省略");
        markdown += "〔已省略外部或未知资源〕";
      }
    }
    markdown += text.slice(at);
    ensure(
      !/\d{14}-[a-z0-9]{7}|siyuan:|assets\/|\(\(|file:\/\//i.test(markdown),
      "有无法安全处理的引用或路径，请回思源检查。",
    );
    ensure(
      (await this.raw(doc.id)) === raw &&
        (await this.attrs(doc.id)).updated === attr.updated,
      "源稿正在变化，请稍后重新检查。",
    );
    const Snippets: Record<string, string> = {};
    const children = await this.api("block/getChildBlocks", { id: doc.id });
    ensure(Array.isArray(children));
    for (const block of children) {
      if (
        !blocks.includes(block.id) ||
        !["p", "h"].includes(block.type) ||
        typeof block.content !== "string"
      )
        continue;
      const text = block.content.trim().slice(0, 100);
      if (
        text &&
        markdown.includes(text) &&
        !/[<>\[\]{}]|\d{14}-[a-z0-9]{7}|siyuan:|assets\//i.test(text)
      )
        Snippets[block.id] = text;
    }
    const page: Page = {
      Snippets,
      Tables: frozen.tables,
      Selections: frozen.selections,
      Source: doc.id,
      Title: doc.title,
      SourceTitleMark: await hash(doc.title),
      SourceOrderMark: Number.isSafeInteger(doc.sourceSort)
        ? await hash(String(doc.sourceSort))
        : "",
      RelaxRefs: await Promise.all(
        [...frozen.relax].map((ref) => hash("relation:" + ref)),
      ),
      Markdown: markdown,
      Parent:
        doc.ancestors
          .slice(1)
          .reverse()
          .find((k) => selected.has(k)) || "",
      Ancestors: doc.ancestors,
      Alias: "",
      Summary: "",
      Tags: [],
      Order: doc.order,
      Files: files,
      Refs: refs,
      Blocks: blocks,
      Cover: "",
      Edits: [...preferences].some(
        ([key, value]) => key.startsWith(doc.id + "/") && value.edited,
      )
        ? ["dynamic"]
        : [],
      Stamp: await hash(
        JSON.stringify([
          doc.id,
          doc.ancestors,
          doc.title,
          markdown,
          blocks,
          Snippets,
          refs,
          files.map((f) => [f.Name, f.Hash]),
          frozen.tables,
        ]),
      ),
      ReviewStamp: await hash(
        JSON.stringify([
          // Enumeration order is reviewed separately and must not turn a
          // newly inserted sibling into an edit of every approved page.
          { ...doc, order: 0 },
          raw,
          files.map((f) => f.Hash),
          frozen.tables,
          frozen.text,
        ]),
      ),
    };
    return {
      page,
      warnings: [...warnings],
      risky:
        warnings.size > 0 ||
        frozen.complex ||
        complex ||
        !!refs.length ||
        /\||\[\[|https?:/.test(markdown.replace(/\[\[file:\d+\]\]/g, "")),
    };
  }
}
