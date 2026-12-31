import {
  Source,
  valid,
  hash,
  mark,
  ensure,
  reduceSource,
  type Page,
  type Row,
  type Local,
} from "./source.ts";
import { DynamicPending } from "./snapshots.ts";
import {
  deletionIndex,
  deletionReceipt,
  currentWitness,
  type Witness,
} from "./deletions.ts";
export const hint = "仅显示本设备获准范围。完整核对与全部撤回请到 Web 后台。";
export const uid = () => crypto.randomUUID();
const capabilities = [
  "birth",
  "cells",
  "checks",
  "preview",
  "edits",
  "delete-witness",
  "diff",
  "guardrefs",
  "selection",
];
const contractTag = "1.4-content1-rules3-" + capabilities.join("-");
const mismatch =
  "内容格式或识别规则不兼容，已停止送稿。请安装配套版本，仍可在 Web 后台核对和撤回。";
export function checkContract(c?: Row) {
  ensure(
    c?.Major === 1 &&
      Number.isSafeInteger(c.Minor) &&
      c.Minor >= 4 &&
      c.Content === 1 &&
      c.Rules === 3 &&
      Array.isArray(c.Capabilities) &&
      capabilities.every((k) => c.Capabilities.includes(k)),
    mismatch,
  );
}
export function normalize(raw: string) {
  const u = new URL(raw.trim());
  ensure(
    !u.password &&
      !u.username &&
      !u.search &&
      !u.hash &&
      (u.pathname === "/" ||
        u.pathname === "/admin/" ||
        u.pathname === "/admin") &&
      (u.protocol === "https:" ||
        (u.protocol === "http:" &&
          ["localhost", "127.0.0.1"].includes(u.hostname))),
    "请填写 HTTPS 管理地址或本机测试地址。",
  );
  return u.origin + "/";
}
export class Client {
  base: string;
  proof = uid() + uid();
  device = "";
  last = 0;
  uncertain = new Set<string>();
  record = new Map<string, Row>();
  signal: AbortSignal;
  constructor(base: string, signal: AbortSignal) {
    this.signal = signal;
    this.base = normalize(base);
  }
  async post(path: string, body: Row | Uint8Array) {
    const binary = body instanceof Uint8Array;
    let r: Response;
    try {
      r = await fetch(this.base + "api/v1/device/" + path, {
        method: "POST",
        headers: {
          "Content-Type": binary
            ? "application/octet-stream"
            : "application/json",
          "X-Device": this.device,
          "X-Proof": this.proof,
          "X-Lantern": "1",
          "X-Lantern-Contract": contractTag,
        },
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
        signal: AbortSignal.any([this.signal, AbortSignal.timeout(45000)]),
        body: binary ? new Uint8Array(body) : JSON.stringify(body),
      });
    } catch {
      throw Error(
        "连接中断，结果待核实。请检查平台地址并核实原操作，勿重复发稿。",
      );
    }
    const out = await r.json().catch(() => null);
    if (!r.ok || !out) {
      const msg: Row = {
        401: "身份失效，请重新配对。",
        403: "需在 Web 后台核对授权或批准本次候选。",
        404: "该操作不可用。",
        409: "基准、授权或期限已变化，请重新核对预览。",
        412: mismatch,
        422: "请检查范围、附件、别名和访问条件。",
        429: "请求过多，请稍后重试。",
      };
      throw Object.assign(
        Error(
          out?.Error === "cover"
            ? "原封面已变化，请选择新封面或勾选清除封面。"
            : msg[r.status] || "结果待核实，请查询原操作。",
        ),
        { known: !r.ok && r.status < 500, status: r.status },
      );
    }
    return out as Row;
  }
  async pair(name: string, requested = "") {
    const contract = await this.post("pair", { Action: "capabilities" }).catch(
      () => {
        throw Error(
          "无法确认平台协议。请检查地址、网络与服务版本后重新配对。现有内容仍可在后台管理。",
        );
      },
    );
    checkContract(contract);
    const p = await this.post("pair", {
      Action: "pair",
      Name: name,
      Proof: this.proof,
      ...(contract.SingleShare && valid(requested)
        ? { Requested: requested }
        : {}),
    });
    this.device = p.Device;
    return p;
  }
  async call(r: Row) {
    if (
      ["begin", "group", "sync", "remove", "revoke", "protect"].includes(
        r.Action,
      )
    ) {
      const check = await this.post("action", { ...r, Authorize: true });
      r.Permit = check.Permit;
    }
    if (r.ID && r.Action !== "query") this.uncertain.add(r.ID);
    try {
      const out = await this.post("action", r);
      if (r.ID) {
        this.uncertain.delete(r.ID);
        const previous = this.record.get(r.ID);
        const preview = out.Pages?.length === 1 ? out.Pages[0] : undefined;
        this.record.set(r.ID, {
          title: preview?.Title || previous?.title,
          change: preview?.Change || previous?.change,
          ID: r.ID,
          State: out.State,
          Effective: out.Effective,
        });
      }
      return out;
    } catch (e: any) {
      if (e.known && r.Action !== "query") this.uncertain.delete(r.ID);
      throw e;
    }
  }
  async snapshot() {
    const d = await this.call({ Action: "snapshot" });
    ensure(d.Protocol === 1, mismatch);
    checkContract(d.Contract);
    this.last = Date.now();
    return d;
  }
  async reconcile() {
    for (const ID of [...this.uncertain])
      await this.call({ Action: "query", ID });
    return this.snapshot();
  }
  async stage(
    intent: Row,
    pages: Page[],
    ID = uid(),
    progress = (text: string) => {},
  ) {
    progress("登记候选…");
    const o = await this.call({
      ID,
      Action: "begin",
      Intent: { ...intent, Sources: pages.map((a) => a.Source) },
    });
    ensure(o.State === "ready", "请核对原操作。");
    const sent = new Set<string>();
    for (const page of pages)
      for (const file of page.Files) {
        if (sent.has(file.Hash)) continue;
        for (let i = 0; i < file.Size; i += 1048576) {
          progress(
            "传送附件 " +
              file.Name +
              " · " +
              Math.floor((100 * i) / file.Size) +
              "%",
          );
          await this.post(
            "upload?op=" + ID + "&hash=" + file.Hash + "&part=" + i / 1048576,
            file.content.slice(i, i + 1048576),
          );
        }
        sent.add(file.Hash);
      }
    progress("生成读者预览…");
    return this.call({
      Action: "stage",
      ID,
      Confirm: o.Confirm,
      Docs: pages.map(({ ReviewStamp: _localProof, ...p }) => ({
        ...p,
        Files: p.Files.map(({ Name, Size, Hash }) => ({ Name, Size, Hash })),
      })),
    });
  }
}
// The device keeps concrete text and filenames local. A check report only
// carries the approved destination/member IDs and one bounded reason code.
export async function compareSource(previous: Row, page: Page) {
  const details: string[] = [];
  let reason = "changed";
  if (
    previous.SourceTitleMark && page.SourceTitleMark
      ? previous.SourceTitleMark !== page.SourceTitleMark
      : !previous.TitleFixed &&
        !!previous.Title &&
        previous.Title !== page.Title
  ) {
    details.push(
      "标题变化 · " +
        previous.Title +
        " → " +
        page.Title +
        (previous.TitleFixed ? "（保留公开标题覆盖）" : ""),
    );
  }
  const selections = page.Selections || [];
  for (const saved of previous.Selections || []) {
    if (saved.Kind !== "table") continue;
    const current = selections.find(
      (a) => a.Kind === "table" && a.Key === saved.Key,
    );
    if (!current) throw new DynamicPending();
    if (current.Evidence !== saved.Evidence) {
      details.push("已选单元格或列名有变化，请重新审阅该处表格");
      reason = "complex";
    }
  }
  if (previous.BodyMark && previous.BodyMark !== (await hash(page.Markdown)))
    details.push(
      page.Markdown.trim() ? "正文有变化" : "正文已清空，等待人工核对",
    );
  if (
    previous.SourceOrderMark &&
    page.SourceOrderMark &&
    previous.SourceOrderMark !== page.SourceOrderMark
  )
    details.push("来源索引顺序有变化，请核对同级序号");
  if (
    previous.Ancestors &&
    previous.Ancestors.join("/") !== page.Ancestors.join("/")
  )
    details.push("来源位置已变化");
  if (previous.ReferenceReview)
    details.push("引用目标版本或授权已变化，请重新审阅");
  const files: Row[] = previous.ApprovedFiles || [];
  const used = new Set<number>();
  for (const f of files) {
    let j = page.Files.findIndex(
      (v, i) => !used.has(i) && v.Name === f.Name && v.Hash === f.Hash,
    );
    if (j < 0)
      j = page.Files.findIndex((v, i) => !used.has(i) && v.Name === f.Name);
    if (j < 0) {
      details.push("移除附件 · " + f.Name);
      reason = "asset";
      continue;
    }
    used.add(j);
    const next = page.Files[j];
    if (next.Hash !== f.Hash) {
      details.push(
        "同名换件 · " +
          f.Name +
          " · " +
          (f.Hash?.slice(0, 12) || "原摘要未知") +
          " → " +
          next.Hash.slice(0, 12),
      );
      reason = "asset";
    }
  }
  for (const [i, f] of page.Files.entries())
    if (!used.has(i)) {
      details.push("新增附件 · " + f.Name);
      reason = "asset";
    }
  if (!details.length && previous.Stamp !== page.Stamp)
    details.push("来源内容或关联材料有变化，请检查预览");
  return { reason, details };
}

export class Sync {
  queue = new Map<
    string,
    {
      id: string;
      stamp: string;
      at: number;
      confirm: string;
      epoch: number;
      title: string;
      target: string;
      source: string;
      proof?: string;
    }
  >();
  baseline = new Map<string, Map<string, string>>();
  status = "首次连接将核对已有成员。";
  issues: Row[] = [];
  comparisons: {
    target: string;
    source: string;
    title: string;
    details: string[];
  }[] = [];
  pending: {
    target: string;
    root: string;
    kind: string;
    source: Local;
    reason?: string;
  }[] = [];
  private witnesses = new Map<string, Witness>();
  closed: number = 0;
  unavailable?: () => void;
  checkedAt = 0;
  private flight?: Promise<void>;
  client: Client;
  source: Source;
  constructor(client: Client, source: Source) {
    this.client = client;
    this.source = source;
  }
  async report(
    s: Row,
    d: Local,
    kind: string,
    mode: string,
    proof: string,
    creation?: Row,
  ) {
    const rules: Row[] = (s.Observers || []).filter(
      (r: Row) =>
        r.Class === kind &&
        (d.id === r.Root || d.ancestors.includes(r.Root)) &&
        !(r.Exclude || []).some(
          (k: string) => k === d.id || d.ancestors.includes(k),
        ),
    );
    if (rules.length !== 1) return false;
    const rule = rules[0],
      key = d.id + "/" + kind,
      prev = s.Facts[key];
    if (
      prev?.Epoch === rule.Epoch &&
      prev?.Rule === rule.ID &&
      prev?.Kind === mode &&
      prev?.Proof === proof &&
      JSON.stringify(prev.Path) === JSON.stringify(d.ancestors)
    )
      return true;
    const msg = {
      ...creation,
      Root: rule.ID,
      Kind: kind,
      Mode: mode,
      Source: d.id,
      Sources: d.ancestors,
      Proof: proof,
      Order: (s.Orders[key] || 0) + 1,
      Epoch: rule.Epoch,
    };
    const challenge = await this.client.post("action", {
      ...msg,
      Action: "challenge",
    });
    await this.client.post("action", {
      ...msg,
      ID: uid(),
      Action: "observe",
      Challenge: challenge.Challenge,
    });
    s.Orders[key] = msg.Order;
    s.Facts[key] = {
      ...msg,
      Device: this.client.device,
      Rule: rule.ID,
      Path: d.ancestors,
      Kind: mode,
    };
    return true;
  }
  async verify(s: Row, d: Local, attrs: Row, raw?: string) {
    const previous = s.Facts[d.id + "/path"];
    const boundary = (s.Observers || []).find(
      (r: Row) =>
        r.ID === previous?.Rule &&
        r.Epoch === previous?.Epoch &&
        r.Class === "path",
    );
    if (
      boundary &&
      d.id !== boundary.Root &&
      !d.ancestors.includes(boundary.Root) &&
      previous.Path?.includes(boundary.Root)
    ) {
      if (previous.Kind !== "left")
        await this.report(
          s,
          { ...d, ancestors: previous.Path },
          "path",
          "left",
          await hash(JSON.stringify([d.id, d.revision, "left"])),
        );
      return false;
    }
    const state = mark(attrs);
    if (state === "draft" || state === "exclude") {
      await this.report(s, d, "restriction", state, await hash(state));
      return false;
    }
    if (
      state === "private" ||
      (raw && /custom-private\s*=\s*"(?!false"|off"|0"|no"|")/.test(raw))
    ) {
      await this.report(s, d, "private", "private", await hash("private"));
      return false;
    }
    if (raw !== undefined) {
      try {
        reduceSource(raw);
      } catch {
        return false;
      }
    }
    const prev = s.Facts[d.id + "/path"];
    const mode =
      prev && JSON.stringify(prev.Path) !== JSON.stringify(d.ancestors)
        ? "moved"
        : prev?.Kind === "moved"
          ? "moved"
          : prev?.Kind === "created"
            ? "created"
            : "clear";
    if (mode !== "created")
      await this.report(
        s,
        d,
        "path",
        mode,
        await hash(JSON.stringify(d.ancestors)),
      );
    await this.report(s, d, "restriction", "clear", await hash("clear"));
    if (raw !== undefined)
      await this.report(s, d, "private", "clear", await hash("clear"));
    return true;
  }
  private generation = 0;
  reset() {
    this.generation++;
    this.queue.clear();
    this.baseline.clear();
    this.witnesses.clear();
    this.issues = [];
    this.comparisons = [];
    this.pending = [];
  }
  run() {
    // A user-initiated check and a host event share one collection cycle.
    return (this.flight ??= this.collectCycle().finally(() => {
      this.flight = undefined;
    }));
  }
  private async collectCycle() {
    const generation = this.generation;
    try {
      const c = this.client;
      let s = await c.reconcile();
      const rules: Row[] = s.Observers || [];
      const canCheck = rules.some(
        (r) => r.Device === c.device && r.Class === "path",
      );
      const buckets = canCheck
        ? await deletionIndex(this.source).catch(() => null)
        : null;
      this.closed = 0;
      if (!buckets) this.witnesses.clear();
      if (buckets)
        for (const [id, w] of this.witnesses) {
          if (generation !== this.generation || c.signal.aborted) return;
          const fact = s.Facts[id + "/path"];
          if (
            !s.Dest.some(
              (d: Row) =>
                d.Pages.some((a: Row) => a.Source === id) &&
                (!d.Follow ? d.Kind !== "share" : true),
            ) ||
            !currentWitness(fact, w.doc, c.device, rules)
          ) {
            this.witnesses.delete(id);
            continue;
          }
          const receipt = await deletionReceipt(
            this.source,
            w,
            buckets,
            fact,
            c.device,
            rules,
          ).catch(() => undefined);
          if (!receipt || generation !== this.generation || c.signal.aborted)
            continue;
          if (
            await this.report(s, w.doc, "path", "deleted", receipt, {
              Scope: "history-delete-v1",
            })
          ) {
            this.witnesses.delete(id);
            this.closed++;
          }
        }
      if (this.closed) s = await c.snapshot();
      const comparisons: typeof this.comparisons = [],
        issues: Row[] = [],
        pending: typeof this.pending = [];
      const issue = (Target: string, Source: string, Reason: string) => {
        issues.push({ Target, Source, Reason });
      };
      let unknown = 0,
        changed = 0,
        review = 0;
      const trees = new Map<string, Local[]>(),
        checked = new Map<string, boolean>();
      const nodes = new Map<string, Local>();
      async function tree(
        source: Source,
        box: string,
        root?: string,
        descendants = false,
      ) {
        const cacheKey = [box, root, descendants].join("/");
        if (!trees.has(cacheKey)) {
          const list = await source.tree(box, root, descendants);
          trees.set(cacheKey, list);
          for (const d of list) nodes.set(d.id, d);
        }
        return trees.get(cacheKey)!;
      }
      for (const dest of s.Dest as Row[]) {
        if (!["live", "draft"].includes(dest.Status)) continue;
        const fixed = dest.Kind === "share" && !dest.Follow;
        const rows: Row[] = dest.Pages;
        const scopes = Object.values(dest.Scopes || {}) as Row[];

        for (const scope of scopes) {
          if (
            scope.Kind === "doc" &&
            !rows.some((p) => p.Source === scope.Root)
          )
            continue;
          if (c.signal.aborted || generation !== this.generation) return;
          try {
            const box =
              scope.Kind === "book"
                ? scope.Root
                : (await this.source.locate(scope.Root)).box;
            const all = await tree(
              this.source,
              box,
              scope.Kind === "book" ? undefined : scope.Root,
              scope.Kind === "tree",
            );
            const available = new Map(all.map((d) => [d.id, d]));
            const selected = new Set<string>(rows.map((p) => p.Source));
            const inside = all.filter(
              (r) =>
                scope.Root === r.id ||
                (scope.Kind !== "doc" && r.ancestors.includes(scope.Root)),
            );
            const linked = rows.filter((r) => r.Root === scope.Root);
            const watched = new Set([
              ...linked.map((a) => a.Source),
              ...(fixed || dest.Single || dest.Status !== "live"
                ? []
                : inside.map((a) => a.id)),
            ]);
            const auto =
              !fixed &&
              dest.Status === "live" &&
              scope.Owner === c.device &&
              scope.Mode !== "manual";
            const prefix = dest.ID + "/" + scope.Root + "/" + scope.Epoch;
            for (const oldKey of this.queue.keys())
              if (
                oldKey.startsWith(dest.ID + "/" + scope.Root + "/") &&
                !oldKey.startsWith(prefix + "/")
              )
                this.queue.delete(oldKey);
            const first = !this.baseline.has(prefix);
            if (first) this.baseline.set(prefix, new Map());
            const base = this.baseline.get(prefix)!;
            for (const src of watched) {
              if (c.signal.aborted || generation !== this.generation) return;
              try {
                let d = available.get(src);
                if (!d) {
                  const b = (await this.source.locate(src)).box;
                  d = (await tree(this.source, b, src)).find(
                    (a) => a.id === src,
                  );
                }
                ensure(d);
                const old = linked.find((a) => a.Source === src);
                if (!old && !dest.NewMembers?.[scope.Root]?.includes(src)) {
                  if (
                    dest.Grant?.Rights?.includes("publish") &&
                    inside.some((a) => a.id === src) &&
                    !selected.has(src) &&
                    !dest.Exclude?.some(
                      (k: string) => k === src || d!.ancestors.includes(k),
                    )
                  ) {
                    review++;
                    pending.push({
                      target: dest.ID,
                      root: scope.Root,
                      kind: scope.Kind,
                      source: d,
                      reason: "未取得本处新建回执，普通新增、移入及恢复须核对",
                    });
                  }
                  base.set(src, "pending");
                  continue;
                }
                // Never read excluded new bodies for an automatic task, and never
                // silently broaden a root selected as single-page.

                const history = s.Facts[src + "/path"];
                if (
                  old &&
                  history &&
                  history.Path?.length &&
                  history.Path.join("/") !== d.ancestors.join("/")
                ) {
                  // The location is positively known even if the body now fails to load.
                  if (
                    !(await this.verify(s, d, await this.source.attrs(src)))
                  ) {
                    issue(dest.ID, src, "restricted");
                    continue;
                  }
                }
                let ok = true;
                for (const key of [...d.ancestors.slice(1), d.id]) {
                  if (!checked.has(key)) {
                    const row = nodes.get(key);
                    ensure(row);
                    const attrs = await this.source.attrs(key);
                    const raw =
                      mark(attrs) === "clear"
                        ? await this.source.raw(key)
                        : undefined;
                    checked.set(key, await this.verify(s, row, attrs, raw));
                  }
                  if (!checked.get(key)) {
                    ok = false;
                    break;
                  }
                }
                if (!ok) {
                  this.queue.delete(prefix + "/" + src);
                  base.set(src, "pending");
                  if (old) issue(dest.ID, src, "restricted");
                  review++;
                  continue;
                }
                if (!inside.some((a) => a.id === src)) {
                  if (old) issue(dest.ID, src, "restricted");
                  continue;
                }
                if (old && !fixed && dest.Status === "live" && buckets) {
                  const fact = s.Facts[src + "/path"];
                  if (currentWitness(fact, d, c.device, rules))
                    this.witnesses.set(src, {
                      doc: d,
                      buckets,
                      order: fact.Order,
                      rule: fact.Rule,
                      epoch: fact.Epoch,
                    });
                }
                if (!auto && !old) continue;
                // Process one member at a time. Keeping each FilePart until
                // the end of a full book scan would retain all attachment bytes.
                const { page, risky: complex } = await this.source.collect(
                  d,
                  selected,
                  new Map(),
                  old?.RequiredRefs || [],
                  old,
                );
                let diff: Awaited<ReturnType<typeof compareSource>> | undefined;
                if (old) {
                  diff = await compareSource(old, page);
                  if (diff.details.length)
                    comparisons.push({
                      target: dest.ID,
                      source: src,
                      title: old.Title,
                      details: diff.details,
                    });
                  if (!auto) {
                    base.set(src, page.Stamp);
                    if (diff.details.length || old.Hold) {
                      issue(
                        dest.ID,
                        src,
                        diff.reason === "asset"
                          ? "asset"
                          : complex
                            ? "complex"
                            : "changed",
                      );
                      review++;
                    }
                    continue;
                  }
                }
                const previousFiles = old?.ApprovedFiles || [];
                const risky =
                  complex ||
                  page.Files.length !== previousFiles.length ||
                  page.Files.some(
                    (f, i) =>
                      f.Name !== previousFiles[i].Name ||
                      f.Hash !== previousFiles[i].Hash,
                  );
                const k = prefix + "/" + src;
                const prev = this.queue.get(k);
                if (
                  prev &&
                  (prev.stamp !== page.Stamp ||
                    prev.proof !== page.ReviewStamp ||
                    risky)
                ) {
                  await c.call({ Action: "cancel", ID: prev.id });
                  this.queue.delete(k);
                }
                if (!page.Markdown.trim()) {
                  if (!old)
                    pending.push({
                      target: dest.ID,
                      root: scope.Root,
                      kind: scope.Kind,
                      source: d,
                      reason: "空白文档未发布，请先写入正文",
                    });
                  else issue(dest.ID, src, "empty");
                  review++;
                  continue;
                }
                if (first) {
                  base.set(src, page.Stamp);
                  if (!old || old.Stamp !== page.Stamp) {
                    if (old) issue(dest.ID, src, diff?.reason || "changed");
                    else
                      pending.push({
                        target: dest.ID,
                        root: scope.Root,
                        kind: scope.Kind,
                        source: d,
                        reason:
                          "未取得本处新建回执，普通新增、移入及恢复须核对",
                      });
                    review++;
                  }
                  continue;
                }
                // First sighting never proves a creation. Require an independent positive
                // receipt for this exact path, plus server validation of rule and epoch.
                const authorized =
                  dest.NewMembers?.[scope.Root]?.includes(src) === true;
                const fresh =
                  !old && scope.Mode === "all" && authorized && !base.has(src);
                if (
                  (!fresh &&
                    (!old || old.Hold || !old.Approved || !base.has(src))) ||
                  risky
                ) {
                  if (
                    old?.Stamp === page.Stamp &&
                    !old.Hold &&
                    !old.ReferenceReview
                  )
                    continue;
                  if (old)
                    issue(
                      dest.ID,
                      src,
                      complex ? "complex" : risky ? "asset" : "changed",
                    );
                  else
                    pending.push({
                      target: dest.ID,
                      root: scope.Root,
                      kind: scope.Kind,
                      source: d,
                      reason: risky
                        ? "附件、引用或动态内容需要审阅"
                        : "未获自动纳入资格，需人工确认",
                    });
                  review++;
                  continue;
                }
                if (old?.Stamp === page.Stamp) {
                  base.set(src, page.Stamp);
                  continue;
                }
                if (!fresh && base.get(src) !== old?.Stamp) {
                  issue(dest.ID, src, "conflict");
                  review++;
                  continue;
                }
                if (generation !== this.generation || c.signal.aborted) return;
                if (!this.queue.has(k)) {
                  const candidate = await c.stage(
                    {
                      Target: dest.ID,
                      Root: scope.Root,
                      Kind: scope.Kind,
                      Auto: true,
                    },
                    [page],
                  );
                  if (generation !== this.generation || c.signal.aborted)
                    return;
                  this.queue.set(k, {
                    id: candidate.ID,
                    stamp: page.Stamp,
                    title: page.Title,
                    target: dest.ID,
                    source: src,
                    proof: page.ReviewStamp,
                    confirm: candidate.Confirm,
                    at: Date.now(),
                    epoch: scope.Epoch,
                  });
                } else if (prev && Date.now() - prev.at >= 60000) {
                  this.queue.delete(k);
                  await c.call({
                    Action: "commit",
                    ID: prev.id,
                    Confirm: prev.confirm,
                  });
                  base.set(src, page.Stamp);
                  changed++;
                }
              } catch (error) {
                this.queue.delete(prefix + "/" + src);
                if (error instanceof DynamicPending) {
                  const old = linked.find((a) => a.Source === src);
                  if (old) {
                    comparisons.push({
                      target: dest.ID,
                      source: src,
                      title: old.Title,
                      details: [error.message],
                    });
                    issue(dest.ID, src, "complex");
                  }
                  base.set(src, "pending");
                  review++;
                  continue;
                }
                base.set(src, "pending");
                if (linked.some((a) => a.Source === src))
                  issue(dest.ID, src, "missing");
                unknown++;
              }
            }
          } catch {
            for (const row of rows.filter((r) => r.Root === scope.Root))
              issue(dest.ID, row.Source, "missing");
            const key = dest.ID + "/" + scope.Root + "/" + scope.Epoch;
            this.baseline.delete(key);
            for (const pendingKey of this.queue.keys())
              if (pendingKey.startsWith(key + "/"))
                this.queue.delete(pendingKey);
            unknown++;
          }
        }
      }
      if (generation !== this.generation || c.signal.aborted) return;
      await c.post("action", {
        Action: "reportCheck",
        Issues: issues.slice(0, 1000),
      });
      if (generation !== this.generation || c.signal.aborted) return;
      this.comparisons = comparisons;
      this.issues = issues;
      this.pending = pending;
      this.checkedAt = Date.now();
      this.status =
        "核对完成 · 差异 " +
        comparisons.length +
        " · 更新 " +
        changed +
        " · 已核删除 " +
        this.closed +
        " · 稳定等待 " +
        this.queue.size +
        " · 待审 " +
        review +
        " · 来源待核实 " +
        unknown +
        (issues.length > 1000
          ? " · 后台仅接收前 1,000 条，完整结果请在本机查看"
          : "") +
        (unknown
          ? "。最后合规版本仍可能可读，请在后台仅撤同步副本或撤回全部去向。"
          : "");
    } catch {
      this.status = "连接或操作待核实。重连后先查原结果。";
      this.reset();
      if (!this.client.signal.aborted) this.unavailable?.();
    }
  }
}
