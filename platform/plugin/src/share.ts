import {
  type Row,
  type Local,
  type Source,
  ensure,
  mark,
  reduceSource,
} from "./source.ts";
import type { Client } from "./client.ts";

export function choices(s: Row, doc: Local) {
  const path = [...doc.ancestors, doc.id],
    under = (id: string) => path.includes(id);
  const g = s.New,
    canCreate = ["view", "preview", "create"].every((k) =>
      g?.Rights?.includes(k),
    );
  const matches =
    (!g?.Roots?.length || g.Roots.some(under)) &&
    (!g?.Members?.length || g.Members.includes(doc.id)) &&
    !g?.Blocked?.some(under);
  const existing: Row[] = [],
    other: Row[] = [],
    unavailable: Row[] = [];
  for (const d of s.Dest) {
    const p = d.Pages.find((a: Row) => a.Source === doc.id),
      grant = d.Grant;
    const full =
      !grant.Members?.length && !grant.Roots?.length && !grant.Blocked?.length;
    const reason = !["live", "draft"].includes(d.Status)
      ? "已停用、失效或待复开"
      : !full
        ? "仅可查看部分成员"
        : !grant.Rights?.includes("preview")
          ? "缺少审阅预览权限"
          : !grant.Rights?.includes(p ? "update" : "publish")
            ? p
              ? "缺少更新已有副本权限"
              : "缺少首次发布权限"
            : path.some((k) => grant.Manual?.[k]?.Denied) ||
                d.Exclude?.some(under)
              ? "已限制该来源"
              : p?.Hold
                ? "内容待后台复核"
                : !p && d.Kind === "share" && (d.Single || !d.Follow)
                  ? "该链接不能新增成员"
                  : "";
    const item = { ...d, member: p, reason };
    (reason ? unavailable : p ? existing : other).push(item);
  }
  const allowed = canCreate && matches,
    prior = s.CreatedShares?.[doc.id];
  const previous = Boolean(prior || unavailable.some((d) => d.member));
  const sorted = [
    ...existing,
    ...(allowed ? [{ ID: "new", Name: "新建独立分享" }] : []),
    ...other,
  ];
  return {
    sorted,
    unavailable,
    prior,
    previous,
    restricted: canCreate && !matches,
    initial:
      existing.length === 1
        ? existing[0].ID
        : existing.length || previous
          ? ""
          : allowed
            ? "new"
            : other.length === 1
              ? other[0].ID
              : "",
  };
}

export async function one(source: Source, id: string) {
  const books = await source.books(),
    loc = await source.locate(id);
  ensure(
    loc.root_id === id && books.some((b) => b.id === loc.box),
    "笔记本已关闭或文档不可用，请打开原文后重试。",
  );
  const list = await source.tree(loc.box, id, false);
  const doc = list.find((d) => d.id === id);
  ensure(doc);
  return doc;
}
export async function collectOne(source: Source, doc: Local, d: Row) {
  // No observer report, unrelated scan or synchronization cycle on this path.
  const fresh = await one(source, doc.id);
  ensure(
    fresh.box === doc.box &&
      fresh.title === doc.title &&
      fresh.revision === doc.revision &&
      fresh.ancestors.join("/") === doc.ancestors.join("/"),
    "原文或位置已变化，请刷新后再发布。",
  );
  for (const id of [...fresh.ancestors.slice(1), doc.id]) {
    ensure(
      mark(await source.attrs(id)) === "clear",
      "本文或上级文档标记为草稿、排除或私密，未发布。",
    );
    if (id !== doc.id) reduceSource(await source.raw(id));
  }
  const result = await source.collect(
    fresh,
    new Set([doc.id]),
    new Map(),
    d.member?.RequiredRefs || [],
    d.member,
  );
  ensure(result.page.Markdown.trim(), "正文为空，请先保存内容。");
  return result;
}
export function audience(d: Row) {
  if (d.Kind !== "share")
    return d.Status === "draft"
      ? "仅后台可见，启用后对外开放"
      : "发布到站点，访客可见";
  return d.Protected ? "持有链接和密码的人" : "任何持有链接的人";
}
export function sameTarget(d: Row, s: Row, doc: Local) {
  const current = choices(s, doc).sorted.find((x) => x.ID === d.ID) as
    Row | undefined;
  ensure(
    current &&
      (d.ID === "new" ||
        (current.Revision === d.Revision &&
          current.Grant.Epoch === d.Grant.Epoch &&
          current.member?.Version === d.member?.Version &&
          current.Status === d.Status &&
          current.Protected === d.Protected &&
          current.Deadline === d.Deadline)),
    "去向、权限或线上版本已变化，请刷新后核对。",
  );
}
export async function verifiedCommit(
  client: Client,
  source: Source,
  doc: Local,
  d: Row,
  task: Row,
  stamp: string,
  isCurrent: () => boolean,
) {
  const second = await collectOne(source, doc, d);
  ensure(
    second.page.ReviewStamp === stamp,
    "正文或附件已变化，请返回原稿重新发布。",
  );
  sameTarget(d, await client.snapshot(), doc);
  ensure(isCurrent(), "原稿已切换，已停止发布。");
  return client.call({ Action: "commit", ID: task.ID, Confirm: task.Confirm });
}
