import type { Row, Local } from "./source.ts";
import { ensure, hash, valid, mark } from "./source.ts";
import type { Sync } from "./client.ts";

// Separate, interactive author action. Neither a scan nor any server message
// may call this function. It creates exactly one empty note and never retries.
export async function createForScope(
  sync: Sync,
  destination: Row,
  scope: Row,
  name: string,
  makeID: () => string,
) {
  const client = sync.client,
    source = sync.source;
  ensure(
    name.length > 0 && name.length <= 120 && !/[<>\n\r\x00]/.test(name),
    "请填写 1 至 120 字的纯文本标题。",
  );
  ensure(
    scope.Kind === "tree" || scope.Kind === "book",
    "只能在子树或整本范围新建。",
  );
  await sync.run();
  ensure(
    sync.baseline.has(destination.ID + "/" + scope.Root + "/" + scope.Epoch),
    "尚无本轮可信基线。请先重新核对来源。",
  );
  const s = await client.snapshot();
  const d = s.Dest.find((a: Row) => a.ID === destination.ID);
  const live = d?.Scopes?.[scope.Root];
  ensure(
    live?.Epoch === scope.Epoch &&
      live.Mode === "all" &&
      live.Owner === client.device &&
      d.Status === "live" &&
      !d.Single,
    "负责人或自动范围已变化，请重新打开任务。",
  );
  const book =
    scope.Kind === "book" ? scope.Root : (await source.locate(scope.Root)).box;
  const tree = await source.tree(book);
  const parent =
    scope.Kind === "tree" ? tree.find((n) => n.id === scope.Root) : undefined;
  ensure(scope.Kind === "book" || parent, "父文档待核实。");
  const chain = parent ? [...parent.ancestors, parent.id] : [book];
  for (const k of chain.slice(1))
    ensure(
      mark(await source.attrs(k)) === "clear",
      "上级已设为草稿、排除或私密。",
    );
  let parentRevision = parent?.revision;
  if (!parent) {
    const pos = await source.api("filetree/resolveDocPath", {
      notebook: book,
      start: { kind: "root" },
      segments: [],
    });
    ensure(
      pos.status === "resolved" &&
        pos.start?.notebook === book &&
        pos.start.id === null &&
        typeof pos.start.revision === "string" &&
        pos.start.revision,
      "笔记本根位置待核实。",
    );
    parentRevision = pos.start.revision;
  }
  ensure(parentRevision);
  const id = makeID();
  ensure(valid(id) && !tree.some((x) => x.id === id));
  const preflight = {
    Target: d.ID,
    Scope: scope.Root,
    Source: id,
    Sources: chain,
  };
  const plan = await client.post("action", {
    Action: "reserveCreate",
    ...preflight,
  });
  ensure(
    typeof plan.Permit === "string" && plan.Permit && !client.signal.aborted,
  );
  const matches = (a: Row) =>
    a?.id === id &&
    a.notebook === book &&
    a.parentID === (parent?.id ?? null) &&
    a.title?.text === name &&
    Array.isArray(a.segments) &&
    [book, ...a.segments.map((x: Row) => x.id)].join("/") ===
      [...chain, id].join("/") &&
    typeof a.revision === "string" &&
    !!a.revision;
  try {
    const result = await source.api("filetree/createDocByParent", {
      notebook: book,
      parentID: parent?.id ?? null,
      id,
      title: { format: "plain", text: name },
      markdown: "",
      listDocTree: true,
      expectedParentRevision: parentRevision,
    });
    ensure(result.id === id && matches(result.document));
    const readback = await source.api("filetree/getDocPaths", {
      notebook: book,
      ids: [id],
    });
    ensure(
      !readback.missingIDs?.length &&
        readback.documents?.length === 1 &&
        matches(readback.documents[0]) &&
        readback.documents[0].revision === result.document.revision,
    );
    const created: Local = {
      id,
      box: book,
      ancestors: chain,
      title: name,
      order: tree.length,
      revision: result.document.revision,
      created: "",
      updated: "",
    };
    const proof = await hash(
      JSON.stringify([id, book, chain, created.revision]),
    );
    ensure(
      await sync.report(s, created, "path", "created", proof, {
        Target: d.ID,
        Scope: scope.Root,
        Permit: plan.Permit,
      }),
    );
    return id;
  } catch {
    // A timeout may still have created the document. Verify this exact ID only.
    const after = await source
      .api("filetree/getDocPaths", { notebook: book, ids: [id] })
      .catch(() => null);
    throw Error(
      (after?.documents?.some(matches)
        ? "思源已建稿，自动纳入未核实。"
        : "创建结果待核实。") +
        "请先在思源核对 " +
        id +
        "，不要重复新建。",
    );
  }
}
