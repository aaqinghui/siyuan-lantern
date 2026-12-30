import {
  ensure,
  hash,
  valid,
  type Local,
  type Row,
  type Source,
} from "./source.ts";

// Supported path layouts are observational compatibility rules. Only read
// directory metadata through the public API, never a history file or a body.
async function entries(source: Source, path: string) {
  const rows = await source.api("file/readDir", { path });
  ensure(Array.isArray(rows));
  return rows as Row[];
}
function directory(rows: Row[], name: string) {
  return rows.some(
    (a) => a.name === name && a.isDir === true && a.isSymlink === false,
  );
}
export async function deletionIndex(source: Source) {
  const root = await entries(source, "/");
  ensure(directory(root, "data"));
  if (!root.some((a) => a.name === "history")) return new Set<string>();
  ensure(directory(root, "history"));
  const rows = await entries(source, "/history");
  return new Set(
    rows
      .filter(
        (a) =>
          a.isDir === true &&
          a.isSymlink === false &&
          /^\d{4}-\d{2}-\d{2}-\d{6}-delete$/.test(a.name),
      )
      .map((a) => String(a.name)),
  );
}
export type Witness = {
  doc: Local;
  buckets: Set<string>;
  order: number;
  rule: string;
  epoch: number;
};
export function currentWitness(
  fact: Row | undefined,
  d: Local,
  device: string,
  rules: Row[],
): boolean {
  return (
    !!fact &&
    fact.Device === device &&
    fact.Order > 0 &&
    ["clear", "moved", "created"].includes(fact.Kind) &&
    JSON.stringify(fact.Path) === JSON.stringify(d.ancestors) &&
    rules.filter(
      (r) =>
        r.Class === "path" &&
        (r.Root === d.id || d.ancestors.includes(r.Root)) &&
        !(r.Exclude || []).some(
          (n: string) => d.id === n || d.ancestors.includes(n),
        ),
    ).length === 1 &&
    rules.some(
      (r) =>
        r.Class === "path" &&
        r.ID === fact.Rule &&
        r.Epoch === fact.Epoch &&
        r.Device === device,
    )
  );
}
export async function deletionReceipt(
  source: Source,
  anchor: Witness,
  current: Set<string>,
  fresh: Row,
  device: string,
  rules: Row[],
) {
  const { doc: d, buckets, order, rule, epoch } = anchor;
  if (
    !currentWitness(fresh, d, device, rules) ||
    fresh.Order !== order ||
    rule !== fresh.Rule ||
    epoch !== fresh.Epoch
  )
    return;
  if (
    !valid(d.id) ||
    !d.ancestors.every(valid) ||
    d.ancestors[0] !== d.box ||
    !d.revision
  )
    return;
  const candidates = [...current].filter((n) => !buckets.has(n));
  if (!candidates.length || candidates.length > 24) return;
  let witnessed = "";
  for (const bucket of candidates) {
    ensure(/^\d{4}-\d{2}-\d{2}-\d{6}-delete$/.test(bucket));
    let path = "/history/" + bucket;
    let rows = await entries(source, path);
    for (const parent of d.ancestors) {
      if (!directory(rows, parent)) {
        rows = [];
        break;
      }
      path += "/" + parent;
      rows = await entries(source, path);
    }
    if (
      rows.some(
        (x) =>
          x.name === d.id + ".sy" && x.isDir === false && x.isSymlink === false,
      )
    ) {
      if (witnessed) return;
      witnessed = bucket;
    }
  }
  if (!witnessed) return;
  const notebook = (await source.books()).find((a) => a.id === d.box);
  if (!notebook) return;
  const cfg = await source.api("notebook/getNotebookConf", { notebook: d.box });
  if (cfg?.box !== d.box || cfg?.documentCapabilities?.indexState !== "ready")
    return;
  const paths = await source.api("filetree/getDocPaths", {
    notebook: d.box,
    ids: [d.id],
  });
  if (
    paths.documents?.length !== 0 ||
    paths.missingIDs?.length !== 1 ||
    paths.missingIDs[0] !== d.id
  )
    return;
  const live = await source.sql(
    "SELECT id FROM blocks WHERE id='" + d.id + "' LIMIT 1",
  );
  if (live.length !== 0) return;
  return hash(
    JSON.stringify([
      "history-delete-v1",
      device,
      rule,
      epoch,
      order,
      d.id,
      d.ancestors,
      d.revision,
      witnessed,
    ]),
  );
}
