import { ref, computed, nextTick } from "vue";
export type Row = Record<string, any>;
export const data = ref<Row>(),
  notice = ref(""),
  error = ref(""),
  loading = ref(true),
  busy = ref(false),
  recovery = ref(""),
  page = ref(location.hash === "#review" ? "发布记录" : "概览"),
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
    throw Error(
      "连接中断，结果待核实。请先查原操作，未完成的撤回仍有可读风险。",
    );
  }
  const out = await response
    .json()
    .catch(() => ({ Message: "平台响应异常，请检查服务后重新核实。" }));
  if (!response.ok || out.Message) {
    if (response.status === 401 && !r.Reauth) data.value = undefined;
    throw Object.assign(Error(out.Message), {
      known: response.status < 500,
      status: response.status,
    });
  }
  return out;
}
export async function refresh() {
  try {
    const s = await post({ Action: "snapshot" });
    data.value = s;
    error.value = "";
    if (target.value && !current.value) target.value = "";
  } catch (e: any) {
    data.value = undefined;
    error.value = loading.value && e.status === 401 ? "" : e.message;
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
export async function copy(value: string) {
  try {
    await navigator.clipboard.writeText(value);
    notice.value = "已复制，不含访问密码";
  } catch {
    error.value = "复制失败，请选中文本手动复制。";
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
