import { ref, computed, nextTick } from "vue";
export type Row = Record<string, any>;
export const data = ref<Row>(),
  notice = ref(""),
  error = ref(""),
  loading = ref(true),
  offline = ref(false),
  busy = ref(false),
  recovery = ref(""),
  page = ref(
    location.hash === "#devices"
      ? "同步与设备"
      : location.hash === "#review"
        ? "发布记录"
        : "概览",
  ),
  target = ref(""),
  filter = ref(""),
  pending = ref(""),
  preview = ref<Row>(),
  reports = ref<string[]>([]);
export const sites = computed<Row[]>(
  () => data.value?.Dest.filter((d: Row) => d.Kind !== "share") || [],
);
export const shares = computed<Row[]>(
  () => data.value?.Dest.filter((d: Row) => d.Kind === "share") || [],
);
export const current = computed<Row | undefined>(() =>
  data.value?.Dest.find((d: Row) => d.ID === target.value),
);
export const kinds: Record<string, string> = {
  blog: "博客",
  wiki: "知识库",
  manual: "产品手册",
  share: "独立分享",
};
export const states: Record<string, string> = {
  ok: "成功",
  live: "已启用",
  draft: "草拟",
  stopped: "已停用",
  expired: "已到期",
  bin: "回收站",
  revoked: "已撤销",
  held: "待复开",
  cleaning: "清理未完成",
  pending: "等待配对",
  paused: "已暂停",
  active: "已授权",
  manual: "手动",
  members: "自动更新成员",
  all: "自动纳入新增",
  review: "待确认",
  conflict: "基准已变化",
  requested: "待设备核对",
  ready: "传送中",
  blocked: "已阻止",
  cancelled: "已取消",
  done: "已处理",
  checking: "已阻断，等待核清",
  pending_review: "依赖待复核",
  unchanged: "无变化",
  cleanup_failed: "清理未完成",
};
export const actions: Record<string, string> = {
  claim: "认领平台",
  pair: "设备申请",
  device: "设备授权",
  grant: "设置范围",
  observe: "来源核对",
  observeRule: "观察授权",
  stop: "停用站点",
  activate: "启用站点",
  restoreSite: "恢复站点",
  purge: "永久清理",
  shareSettings: "修改分享",
  recover: "找回管理权",
  reset: "更换登录方式",
  verified: "核清撤权",
  withdraw: "全撤来源",
  requireSource: "请求复核",
  sync: "同步设置",
  expandScope: "扩展来源范围",
  publish: "发布内容",
  restore: "备份恢复",
  protect: "调整保护",
  revoke: "撤销链接",
  site: "新建站点",
  editSite: "编辑站点",
  article: "文章设置",
  remove: "单处撤回",
  settings: "平台设置",
  delete: "移入回收站",
  exclude: "排除子树",
  dropScope: "移除根",
  expired: "到期",
};
export const rights: Record<string, string> = {
  view: "查看",
  preview: "审阅预览",
  create: "新建分享",
  publish: "首次发布或新增成员",
  update: "更新已有副本",
  sync: "管理同步",
  protect: "管理保护",
  withdraw: "撤回文章",
  remove: "移除成员",
  revoke: "撤销整条分享",
};
export const values = (r: Row | undefined): Row[] => Object.values(r || {});
export const ids = (s: string) => [
  ...new Set(s.split(/[，,\s]+/).filter(Boolean)),
];
export const stamp = (n: number) =>
  n
    ? new Date(n).toLocaleString("zh-CN", {
        timeZone: data.value?.Zone || "Asia/Shanghai",
        hour12: false,
      })
    : "—";
export const short = (s: string) => s?.slice(0, 8);
export const dest = (id: string): Row | undefined =>
  data.value?.Dest.find((d: Row) => d.ID === id);
export const name = (id: string) =>
  dest(id)?.Note ||
  dest(id)?.Name ||
  (id === "new" ? "新建分享" : short(id) || "全平台");
export function go(tab: string, id = "", keyword = "") {
  page.value = tab;
  target.value = id;
  filter.value = keyword;
  notice.value = "";
  error.value = "";
  reports.value = [];
  window.scrollTo(0, 0);
}
// Only admin snapshots contain these URLs. Never infer or build hidden reader addresses.
export const shareTitle = (d: Row) =>
  d.Kind === "share" ? d.Pages[0]?.Title || d.Note || d.Name : d.Name;
export const shareAccess = (d: Row) =>
  d.Status !== "live" || !d.URL
    ? d.NeedsPassword
      ? "需重设密码"
      : "无法访问"
    : d.Protected
      ? "需要密码"
      : "知道链接的人可读";
export function linkTail(d: Row) {
  if (!d.URL || d.Status !== "live" || d.Kind !== "share") return "";
  const path = (x: Row) =>
    String(x.URL || "")
      .replace(/\/+$/, "")
      .split("/")
      .at(-1) || "";
  const value = path(d);
  let size = 6;
  while (
    size < value.length &&
    shares.value.some(
      (x) => x.ID !== d.ID && path(x).endsWith(value.slice(-size)),
    )
  )
    size++;
  return value ? "链接尾码 " + value.slice(-size) : "";
}
export function grantLabel(d: Row) {
  if (!d) return "去向已变化，请刷新";
  return d.Kind === "share"
    ? [
        shareTitle(d),
        d.Pages.length > 1 ? d.Pages.length + " 篇" : "",
        shareAccess(d),
        linkTail(d) || states[d.Status],
        d.Note,
      ]
        .filter(Boolean)
        .join(" · ")
    : [d.Name, kinds[d.Kind], d.URL].filter(Boolean).join(" · ");
}
export const dialog = ref<HTMLDialogElement>(),
  question = ref(""),
  reauth = ref(false),
  answer = ref("");
let resolve: (x: string | null) => void;
export async function ask(label: string, verify = false) {
  question.value = label;
  reauth.value = verify;
  answer.value = "";
  await nextTick();
  dialog.value?.showModal();
  dialog.value?.querySelector("button")?.focus();
  return new Promise<string | null>((r) => (resolve = r));
}
export function finish(ok: boolean) {
  dialog.value?.close();
  resolve(ok ? answer.value : null);
  answer.value = "";
}
let refreshID = 0;
export function clearSession() {
  refreshID++;
  data.value = undefined;
  offline.value = false;
  preview.value = undefined;
  recovery.value = "";
  reports.value = [];
  notice.value = "";
  pending.value = "";
  answer.value = "";
  question.value = "";
  clearCopy();
  if (dialog.value?.open) finish(false);
}
export async function post(r: Row, identity = false): Promise<Row> {
  let response: Response;
  try {
    response = await fetch(
      "/api/v1/" + (identity ? "identity" : "admin/action"),
      {
        method: "POST",
        redirect: "error",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Lantern": "1" },
        body: JSON.stringify(r),
        signal: AbortSignal.timeout(120000),
      },
    );
  } catch {
    if (identity) throw Error("连接中断，请稍后再试。");
    throw Error(
      "连接中断，结果待核实。请先查原操作，未完成的撤回仍有可读风险。",
    );
  }
  const out = await response
    .json()
    .catch(() => ({ Message: "平台响应异常，请检查服务后重新核实。" }));
  if (!response.ok || out.Message) {
    if (response.status === 401 && !identity && r.Reauth) {
      // A 401 covers two failures. Probe exactly once and never replay the write.
      let message = "本次登录口令不正确，请重新核对。";
      try {
        await post({ Action: "snapshot" });
      } catch (err: any) {
        if (err.status === 401) {
          clearSession();
          message = "登录已失效，请重新登录。原操作未执行。";
        } else {
          message = "无法确认登录状态。请检查网络并刷新状态，原操作未执行。";
          offline.value = true;
        }
      }
      throw Object.assign(Error(message), { known: true, status: 401 });
    }
    if (
      response.status === 401 &&
      !r.Reauth &&
      !identity &&
      r.Action !== "snapshot"
    )
      clearSession();
    throw Object.assign(Error(out.Message), {
      known: response.status < 500,
      status: response.status,
    });
  }
  return out;
}
export async function refresh() {
  const id = ++refreshID;
  try {
    const s = await post({ Action: "snapshot" });
    if (id !== refreshID) return;
    offline.value = false;
    data.value = s;
    error.value = "";
    if (target.value && !current.value) target.value = "";
  } catch (e: any) {
    if (id !== refreshID) return;
    offline.value = e.status !== 401;
    if (!offline.value) clearSession();
    error.value =
      loading.value && e.status === 401
        ? ""
        : offline.value
          ? "无法刷新状态，已保留当前会话。请检查网络后重试。"
          : e.message;
  } finally {
    loading.value = false;
  }
}
export async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await fn();
  } catch (e: any) {
    error.value = e.message || "操作未完成，请核实当前状态。";
  } finally {
    busy.value = false;
  }
}
export async function act(
  body: Row,
  question = "",
  verify = false,
  after?: (r: Row) => void,
) {
  const pw = question ? await ask(question, verify) : "";
  if (pw === null) return;
  await run(async () => {
    const r: Row = { ID: crypto.randomUUID(), ...body, Reauth: pw };
    let res: Row;
    try {
      res = await post(r);
    } catch (e: any) {
      if (
        !e.known &&
        !["backup", "restore", "drill", "domain", "preview", "query"].includes(
          r.Action,
        )
      )
        pending.value = r.ID;
      throw e;
    }
    if (r.Action === "reset" && res.Recovery) {
      clearSession();
      recovery.value = res.Recovery;
      after?.(res);
      return;
    }
    if (res.Recovery) recovery.value = res.Recovery;
    if (res.Effects) reports.value = res.Effects;
    notice.value =
      (states[res.State] || "操作已完成") +
      " · " +
      stamp(res.Effective || Date.now());
    if (!["drill", "domain", "query", "preview"].includes(r.Action))
      await refresh();
    after?.(res);
  });
}
export async function checkPending() {
  await act({ Action: "query", ID: pending.value }, "", false, (r) => {
    if (!["ready", "review"].includes(r.State)) pending.value = "";
  });
}
export const copyMessage = ref(""),
  copyFailed = ref(false);
let copyID = 0;
export function clearCopy() {
  copyID++;
  copyMessage.value = "";
  copyFailed.value = false;
}
export async function copy(value: string) {
  clearCopy();
  const id = copyID;
  try {
    await navigator.clipboard.writeText(value);
    if (id !== copyID) return;
    copyMessage.value = "已复制，不含访问密码";
    window.setTimeout(() => {
      if (id === copyID) clearCopy();
    }, 3600);
  } catch {
    if (id === copyID) {
      copyFailed.value = true;
      copyMessage.value = "复制失败，请选中文本手动复制。";
    }
  }
}
export function frame(markup: string) {
  return (
    '<!doctype html><meta charset=utf-8><meta http-equiv="Content-Security-Policy" content="default-src &apos;none&apos;; img-src data:; style-src &apos;self&apos;"><link rel="stylesheet" href="/static/reader.css"><article class="prose">' +
    markup +
    "</article>"
  );
}
export const actionFor = (d: Row, action: string, extra: Row = {}) => ({
  Action: action,
  Target: d.ID,
  Revision: d.Revision,
  ...extra,
});
