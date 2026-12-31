import { Plugin, Dialog, getActiveEditor, openTab } from "siyuan";
import { createForScope } from "./new-document.ts";
import { Client, Sync, hint, uid } from "./client.ts";
import {
  Source,
  reduceSource,
  hash,
  ensure,
  mark,
  valid,
  validateMemberCount,
  type Page,
  type Row,
  type Picked,
  type Local,
} from "./source.ts";
import {
  areaDigest,
  inspectAreas,
  forDestination,
  restoreChoices,
  type Choice,
  type Preferences,
} from "./snapshots.ts";
import {
  one,
  collectOne,
  choices,
  audience,
  sameTarget,
  verifiedCommit,
} from "./share.ts";
import "./index.css";

const control = <K extends keyof HTMLElementTagNameMap>(tag: K, text = "") => {
  const e = document.createElement(tag);
  e.textContent = text;
  return e;
};
function field(label: string, value = "", type = "text") {
  const group = control("label", label),
    input = control("input");
  input.type = type;
  input.value = value;
  input.autocomplete = "off";
  group.append(input);
  return { group, input };
}
function select(label: string, items: string[][], value = "") {
  const group = control("label", label),
    input = control("select");
  for (const [key, text] of items) {
    const option = control("option", text);
    option.value = key;
    input.append(option);
  }
  if (value) input.value = value;
  group.append(input);
  return { group, input };
}
function checkbox(label: string, selected = false) {
  const x = field(label, "", "checkbox");
  x.input.checked = selected;
  x.group.className = "lamp-check";
  x.group.prepend(x.input);
  return x;
}
const durationText = (hours: number) =>
  hours % 24 === 0 ? hours / 24 + " 天" : hours + " 小时";
const deadlineText = (t: number) =>
  t
    ? "有效至 " +
      new Date(t).toLocaleString("zh-CN", {
        year: "numeric",
        month: "long",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "长期有效";
const when = (t: number) => (t ? new Date(t).toLocaleString("zh-CN") : "永久");
const label = (d: Row) =>
  (({ wiki: "知识库", manual: "手册", blog: "博客", share: "分享" }) as Row)[
    d.Kind
  ] +
  " · " +
  (d.Kind === "share" && d.Single && d.Pages?.[0]?.Title
    ? d.Pages[0].Title
    : d.Name);
const permitted = (d: Row, r: string) => !!d.Grant?.Rights?.includes(r);
const stateLabel: Row = {
  done: "已生效",
  unchanged: "无变化",
  cancelled: "已取消",
  blocked: "已阻止",
  ready: "材料待传",
  review: "待确认",
  conflict: "基准冲突",
  pending_review: "依赖待核",
  requested: "待核对",
  group: "多处结果",
};
type Step = () => void | Promise<any>;
type ResetControl = { input: HTMLInputElement };
function needsAttention(input: HTMLElement, message: string): never {
  throw Object.assign(new Error(message), { reviewField: input });
}
const destinationName = (d: Row) =>
  d.ID === "new" ? "新建独立分享" : label(d);
type Candidate = {
  task: Row;
  pages: Page[];
  intent: Row;
  display: string;
  preferences: Preferences;
  retainedRefs: Map<string, string[]>;
  sourceOrder: Map<string, number>;
  selectedRoot?: string;
  warnings: string[];
};
export default class Lantern extends Plugin {
  private lifetime = new AbortController();
  private source = new Source(this.lifetime.signal);
  private client?: Client;
  private sync?: Sync;
  private modal?: Dialog;
  private interval?: number;
  private delayed?: number;
  private countdown?: number;
  private binding = new AbortController();
  private hostSyncing = false;
  private readonly changed = ({ detail }: CustomEvent<any>) => {
    // The event carries no authority. Re-read committed state via public APIs.
    if (
      !this.sync ||
      this.hostSyncing ||
      typeof detail?.cmd !== "string" ||
      !/^(?:transactions?|createdoc|removedoc|movedoc|renamedoc|refreshfiletree|refreshdoc|savedoc)$/i.test(
        detail.cmd,
      )
    )
      return;
    clearTimeout(this.delayed);
    this.delayed = window.setTimeout(() => {
      if (!this.busy && !this.hostSyncing) void this.sync?.run();
    }, 1400);
  };
  private readonly syncing = () => {
    this.hostSyncing = true;
    this.sync?.reset();
  };
  private readonly rescan = () => {
    this.hostSyncing = false;
    this.sync?.reset();
    if (!this.busy) void this.sync?.run();
  };
  private readonly locked = () => {
    this.modal?.destroy();
    this.sync?.reset();
  };
  private readonly disconnected = () => {
    if (this.client && this.content) {
      this.status("网络暂不可用。已保留当前选择，恢复后请先核对原结果。");
    }
    this.sync?.reset();
  };
  private cancelPrompt?: () => void;
  private confirmAction(message: string): Promise<boolean> {
    const parent = this.root;
    if (!parent?.isConnected || this.lifetime.signal.aborted)
      return Promise.resolve(false);
    this.cancelPrompt?.();
    const dialog = control("dialog"),
      title = control("h3", "核对影响"),
      description = control("p", message);
    dialog.className = "lamp-confirm";
    dialog.setAttribute("aria-label", "核对影响");
    const cancel = control("button", "取消操作"),
      accept = control("button", "确认执行");
    cancel.type = accept.type = "button";
    accept.className = "lamp-primary";
    dialog.append(title, description, cancel, accept);
    parent.append(dialog);
    return new Promise((resolve) => {
      const finish = (ok: boolean) => {
        this.cancelPrompt = undefined;
        if (dialog.open) dialog.close();
        dialog.remove();
        resolve(ok);
      };
      this.cancelPrompt = () => finish(false);
      cancel.onclick = () => finish(false);
      accept.onclick = () => finish(true);
      dialog.onkeydown = (e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          finish(false);
        }
      };
      dialog.oncancel = (e) => {
        e.preventDefault();
        finish(false);
      };
      dialog.showModal();
      cancel.focus();
    });
  }
  private root?: HTMLElement;
  private content?: HTMLElement;
  private msg?: HTMLElement;
  private selected: Picked = { id: "", box: "", kind: "doc" };
  private pref = "";
  private approved = false;
  private revision = 0;
  private busy = false;
  private async safe(fn: Step) {
    if (this.busy || this.lifetime.signal.aborted) return;
    const opened = this.revision;
    this.busy = true;
    this.clearError();
    this.root?.setAttribute("aria-busy", "true");
    this.status("正在核对…");
    try {
      await fn();
    } catch (e: any) {
      if (this.lifetime.signal.aborted || opened !== this.revision) return;
      if (
        e.status === 401 &&
        !this.pendingPair &&
        this.client &&
        !this.content?.querySelector(".lamp-compose")
      ) {
        this.connection();
      }
      this.showError(
        e.status === 403
          ? "访问被拒绝。请核对后台授权，再刷新原稿。"
          : e.status === 401
            ? "连接已失效。请在「连接平台」检查授权或重新配对。"
            : e.name === "Error"
              ? e.message
              : "来源或网络待核实，请重新检查。",
        e.reviewField,
      );
    } finally {
      this.root?.removeAttribute("aria-busy");
      this.busy = false;
      if (
        this.root &&
        opened !== this.revision &&
        !this.lifetime.signal.aborted
      )
        void this.safe(() => this.startPage());
    }
  }
  private button(text: string, fn: Step, primary = false) {
    const b = control("button", text);
    b.type = "button";
    b.onclick = () => void this.safe(fn);
    if (primary) b.className = "lamp-primary";
    return b;
  }
  private status(text: string) {
    if (this.msg) this.msg.textContent = text;
  }
  private clearError() {
    this.root?.querySelectorAll(".lamp-field-error").forEach((e) => e.remove());
    this.root?.querySelectorAll("[data-lamp-error]").forEach((e) => {
      e.removeAttribute("aria-invalid");
      e.removeAttribute("aria-describedby");
      e.removeAttribute("data-lamp-error");
    });
    this.msg?.classList.remove("lamp-error");
  }
  private showError(message: string, field?: HTMLElement) {
    this.status(message);
    if (!this.root || !this.msg) return;
    const anchor = field && this.root.contains(field) ? field : this.msg;
    this.msg.classList.add("lamp-error");
    if (anchor !== this.msg) {
      for (
        let parent = anchor.parentElement;
        parent && parent !== this.root;
        parent = parent.parentElement
      )
        if (parent instanceof HTMLDetailsElement) parent.open = true;
      const alert = control("p", message);
      alert.className = "lamp-field-error";
      alert.id = "lamp-error-" + uid();
      alert.setAttribute("role", "alert");
      anchor.dataset.lampError = "true";
      anchor.setAttribute("aria-invalid", "true");
      anchor.setAttribute("aria-describedby", alert.id);
      (anchor.closest("label") || anchor).before(alert);
    }
    anchor.focus({ preventScroll: true });
    anchor.scrollIntoView({ block: "center", inline: "nearest" });
  }
  private panel(title: string) {
    const box = control("section");
    box.append(control("h3", title));
    this.content?.append(box);
    return box;
  }
  private reset() {
    clearInterval(this.countdown);
    this.content?.replaceChildren();
    this.clearError();
    this.status("");
  }
  private readonly titleMenu = ({ detail }: CustomEvent<any>) => {
    const id = detail.protyle?.block?.rootID;
    if (valid(id))
      detail.menu.addItem({
        label: "发布与分享",
        icon: "iconUpload",
        click: () => this.open(id),
      });
  };
  private readonly treeMenu = ({ detail }: CustomEvent<any>) => {
    const item = detail.items?.[0];
    if (!item || detail.items.length !== 1) return;
    const book = detail.type === "notebook";
    detail.menu.addItem({
      label: book ? "发布整个笔记本" : "发布与分享",
      icon: "iconUpload",
      click: () =>
        this.open(
          book ? item.notebookId : item.id,
          book ? "book" : "doc",
          item.notebookId,
        ),
    });
  };
  async onload() {
    this.addCommand({
      langKey: "publish",
      execute: () => this.open(),
    });
    this.eventBus.on("click-editortitleicon", this.titleMenu);
    this.eventBus.on("open-menu-doctree", this.treeMenu);
    this.eventBus.on("ws-main", this.changed);
    this.eventBus.on("sync-start", this.syncing);
    this.eventBus.on("sync-end", this.rescan);
    this.eventBus.on("sync-fail", this.rescan);
    this.eventBus.on("closed-notebook", this.rescan);
    this.eventBus.on("lock-screen", this.locked);
    window.addEventListener("focus", this.resumeGrant, {
      signal: this.lifetime.signal,
    });
    window.addEventListener("offline", this.disconnected, {
      signal: this.lifetime.signal,
    });
    try {
      const p = await this.loadData("preferences.json");
      if (typeof p?.base === "string") this.pref = p.base;
    } catch {}
  }
  onLayoutReady() {
    this.addTopBar({
      id: "lantern",
      icon: "iconUpload",
      title: "灯台 · 发布与分享",
      callback: () => this.open(),
    });
  }
  onunload() {
    this.revision++;
    this.cancelPrompt?.();
    this.lifetime.abort();
    clearInterval(this.countdown);
    this.binding.abort();
    clearTimeout(this.delayed);
    this.eventBus.off("ws-main", this.changed);
    this.eventBus.off("sync-start", this.syncing);
    this.eventBus.off("sync-end", this.rescan);
    this.eventBus.off("sync-fail", this.rescan);
    this.eventBus.off("closed-notebook", this.rescan);
    this.eventBus.off("lock-screen", this.locked);
    clearInterval(this.interval);
    this.eventBus.off("click-editortitleicon", this.titleMenu);
    this.eventBus.off("open-menu-doctree", this.treeMenu);
    this.removeTopBar("lantern");
    this.modal?.destroy();
    this.remembered.clear();
    this.sent.clear();
    this.sending.clear();
    this.pendingPair = undefined;
    this.client = undefined;
    this.sync = undefined;
  }
  private open(
    id = getActiveEditor()?.protyle.block.rootID || "",
    kind = "doc",
    box = "",
  ) {
    this.modal?.destroy();
    this.revision++;
    this.selected = { id, box, kind };
    this.original = { ...this.selected };
    this.awaitingGrant = false;
    this.modal = new Dialog({
      title: "灯台 · 发布与分享",
      content: '<div class="lantern-panel"></div>',
      width: "min(680px, 96vw)",
      height: "min(600px, 88vh)",
      destroyCallback: () => {
        this.cancelPrompt?.();
        clearInterval(this.countdown);
        this.revision++;
        this.root = this.content = this.msg = undefined;
        this.modal = undefined;
      },
    });
    this.root = this.modal.element.querySelector(".lantern-panel")!;
    const top = control("nav"),
      main = control("div");
    this.msg = control("p");
    this.msg.setAttribute("role", "status");
    this.msg.tabIndex = -1;
    top.append(
      this.button("分享本文", () => {
        if (this.original) this.selected = { ...this.original };
        return this.startPage();
      }),
      this.button("批量发布", () => this.home()),
      this.button("任务与同步", () => this.tasks()),
      this.button("连接平台", () => this.connection()),
    );
    top.addEventListener("click", (e) => {
      if (e.target instanceof HTMLButtonElement)
        for (const item of top.querySelectorAll("button"))
          item.setAttribute("aria-current", String(item === e.target));
    });
    top.firstElementChild?.setAttribute("aria-current", "true");
    this.root.append(top, this.msg, main);
    this.content = main;
    void this.safe(() => this.startPage());
  }
  private awaitingGrant = false;
  private readonly resumeGrant = () => {
    if (
      !this.awaitingGrant ||
      this.busy ||
      !this.root ||
      !this.content?.querySelector(".lamp-awaiting")
    )
      return;
    this.awaitingGrant = false;
    void this.safe(async () => {
      if (this.pendingPair) await this.acceptPair();
      await this.startPage();
      if (this.content?.querySelector(".lamp-actions"))
        this.status("授权已刷新，尚未发布。");
    });
  };
  private async acceptPair() {
    const c = this.client!;
    const state = await c.post("pair", {
      Action: "check",
      Device: c.device,
      Proof: c.proof,
    });
    ensure(state.Status === "active", "尚未批准，请在后台完成配对。");
    this.pendingPair = undefined;
  }
  private pendingPair?: Row;
  private original?: Picked;
  private sending = new Map<
    string,
    { id: string; device: string; target: string }
  >();
  private sent = new Map<string, Row>();
  private remembered = new Map<
    string,
    { target: string; hours: string; locked: boolean }
  >();
  private adminLink(text = "打开管理后台") {
    const a = control("a", text);
    a.onclick = () => {
      this.awaitingGrant = true;
    };
    a.href = this.client!.base + "admin/#devices";
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  private reviewLink(label = "管理与撤回") {
    const a = this.adminLink(label);
    a.href = this.client!.base + "admin/#review";
    return a;
  }
  private readLink(raw: string) {
    const url = new URL(raw);
    ensure(
      (url.protocol === "https:" ||
        (url.protocol === "http:" &&
          ["127.0.0.1", "localhost"].includes(url.hostname))) &&
        !url.username &&
        !url.password,
      "网页地址异常，请在后台核对。",
    );
    const a = control("a", "查看网页");
    a.href = url.href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  private async startPage() {
    this.reset();
    this.root
      ?.querySelectorAll("nav button")
      .forEach((b, n) => b.setAttribute("aria-current", String(n === 0)));
    const { id, kind } = this.selected,
      rev = this.revision;
    if (kind === "book")
      return this.client && this.approved ? this.home() : this.connection();
    if (!id) {
      this.panel("先打开一篇笔记").append(
        control(
          "p",
          "在思源中打开要分享的文档，或从文档树选择「发布与分享」。",
        ),
        this.button("选择其他文档", () => this.home()),
      );
      this.status("");
      return;
    }
    const doc = await one(this.source, id).catch(() => null);
    if (rev !== this.revision) return;
    if (!doc) {
      this.panel("暂时读不到原稿").append(
        control("p", "请先保存并打开笔记本，再回来刷新。"),
        this.button("重新读取", () => this.startPage(), true),
      );
      this.status("");
      return;
    }
    this.selected = { kind: "doc", box: doc.box, id };
    const top = control("header");
    top.className = "lamp-heading";
    top.append(
      control("small", "当前文档　/　仅本文，不含子文档"),
      control("h2", doc.title || "未命名文档"),
    );
    this.content!.append(top);
    const client = this.client;
    if (!client) return this.connection(true);
    if (this.pendingPair) return this.pairPage(this.pendingPair);
    let s: Row;
    try {
      s = await this.online();
    } catch (e: any) {
      if (rev !== this.revision) return;
      const expired = e.status === 401,
        denied = e.status === 403;
      const section = this.panel(
        expired
          ? "连接已过期或暂停"
          : denied
            ? "此设备暂时无权访问"
            : "暂时连不上管理后台",
      );
      section.append(
        control(
          "p",
          expired
            ? "若后台显示已暂停，请复核后恢复。已过期或已撤销时需重新配对。"
            : denied
              ? "请在「同步与设备」检查这台设备的访问权限。"
              : "已保留原稿和选择。检查网络后重试，不需要重新配对。",
        ),
        this.adminLink(),
        this.button("刷新授权", () => this.startPage(), true),
      );
      if (expired)
        section.append(this.button("重新配对", () => this.connection()));
      this.status("");
      return;
    }
    if (rev !== this.revision) return;
    const current = () =>
      this.revision === rev &&
      this.selected.id === id &&
      client === this.client &&
      !!this.content;
    const key = client.device + "/" + id;
    const pending = this.sending.get(key);
    if (pending) {
      this.panel("上次发布结果待核实").append(
        control("p", "请先查询原操作，避免重复生成链接。"),
        this.button(
          "核实发布结果",
          () => this.resolveSend(key, doc, client),
          true,
        ),
        this.reviewLink("查看发布记录"),
      );
      this.status("");
      return;
    }
    const { sorted, unavailable, prior, initial, restricted } = choices(s, doc);
    const previous = this.sent.get(key);
    if (
      previous &&
      !s.CreatedShares &&
      !sorted.some((d) => d.ID !== "new" && "member" in d)
    ) {
      try {
        const r = await client.call({ Action: "query", ID: previous.ID });
        if (r.Available) this.priorLink(r.URL);
        else this.sent.delete(key);
      } catch {
        this.sent.delete(key);
      }
    } else if (prior && !sorted.some((d) => d.ID === prior.Target))
      this.priorLink(prior.URL);
    if (!current()) return;
    this.status("");
    const main = control("section");
    main.className = "lamp-compose";
    this.content!.append(main);
    const refresh = this.button("刷新授权", () => this.startPage());
    const details = control("details");
    details.append(control("summary", "查看授权范围"));
    details.append(
      control(
        "p",
        s.Name +
          " · " +
          new URL(client.base).host +
          " · 设备 " +
          client.device.slice(0, 8) +
          (s.DeviceUntil ? " · 有效至 " + when(s.DeviceUntil) : ""),
      ),
    );
    for (const d of unavailable)
      details.append(control("p", d.Name + " · " + d.reason));
    details.append(this.adminLink("管理授权"));
    if (!sorted.length) {
      main.classList.add("lamp-awaiting");
      const changed = s.Contract.SingleShare && s.Requested !== id;
      const authorize = this.adminLink("去后台授权");
      authorize.className = "lamp-primary";
      const request = this.button(
        "申请授权这篇文档",
        async () => {
          ensure(current(), "已切换文档，请重新打开。");
          await client.call({
            Action: "requestShare",
            Source: id,
            Root: s.Requested || "",
          });
          if (!current()) return;
          request.replaceWith(authorize);
          this.status("申请已送达。请到后台核对文档并批准，当前权限未改变。");
          this.awaitingGrant = true;
        },
        true,
      );
      main.append(
        control(
          "h3",
          restricted
            ? "本文不在授权范围内"
            : unavailable.length
              ? "目前没有可用的发布权限"
              : "还没有可用的发布去向",
        ),
        control(
          "p",
          s.Contract.SingleShare
            ? changed
              ? "发送当前文档 ID 到已配对的后台。申请不会更改权限，批准后仅替换新建分享范围，不含子文档。"
              : "在「同步与设备」核对申请文档后批准。也可在「配置授权」中选单篇范围，粘贴当前文档 ID。"
            : "在后台「同步与设备」选择「配置授权」→「新建分享」，勾选查看、审阅预览、新建分享。旧版的来源根包含后代，留空允许整个来源域。",
        ),
        control("p", "返回后会刷新授权，仍需你亲自发布。"),
        changed ? request : authorize,
        this.button("刷新授权", () => this.startPage()),
        details,
      );
      details.open = changed || !s.Contract.SingleShare;
      details.append(
        control("p", "当前文档 ID　" + id),
        this.button("复制文档 ID", async () => {
          await navigator.clipboard.writeText(id);
          this.status("已复制文档 ID");
        }),
      );
      return;
    }
    const old = this.remembered.get(key);
    const value =
      old &&
      sorted.some((x) => x.ID === old.target) &&
      !(old.target === "new" && initial !== "new")
        ? old.target
        : previous &&
            this.sent.has(key) &&
            !s.CreatedShares &&
            initial === "new"
          ? ""
          : initial;
    const display = (d: Row) =>
      d.ID === "new"
        ? "新建独立分享"
        : (d.member ? "更新 · " : "新增至 ") +
          d.Name +
          " · " +
          (d.Kind === "share"
            ? d.Protected
              ? "密码链接"
              : "持链接可看"
            : "站点") +
          (d.member ? " · " + (d.member.Title || doc.title) : "") +
          (d.URL &&
          sorted.filter((x) => x.Name === d.Name && x.ID !== "new").length > 1
            ? " · " + new URL(d.URL).pathname.slice(-7, -1)
            : "");
    const selectTarget = select(
      "发布到",
      [["", "请选择去向"], ...sorted.map((d) => [d.ID, display(d)])],
      value,
    );
    main.append(selectTarget.group);
    const options = control("div");
    main.append(options);
    const footer = control("div");
    footer.className = "lamp-actions";
    main.append(footer);
    const below = control("div");
    below.className = "lamp-secondary";
    below.append(refresh, details);
    this.content!.append(below);
    const hrs = field(
        "有效时长（小时）",
        old?.hours || String(s.Days * 24),
        "number",
      ),
      pw = field("访问密码", "", "password");
    const durations = [1, 24, 72, 168, 720];
    if (!durations.includes(s.Days * 24)) durations.push(s.Days * 24);
    const period = select(
      "有效期",
      [
        ...durations
          .sort((a, b) => a - b)
          .map((h) => [String(h), durationText(h)]),
        ["custom", "自定义小时"],
      ],
      durations.includes(Number(hrs.input.value)) ? hrs.input.value : "custom",
    );
    hrs.input.min = "1";
    hrs.input.max = "87600";
    const access = select(
      "谁能看",
      [
        ["password", "持有链接和密码的人"],
        ...(s.PasswordDefault ? [] : [["link", "任何持有链接的人"]]),
      ],
      s.PasswordDefault || old?.locked ? "password" : "link",
    );
    const remember = () =>
      this.remembered.set(key, {
        target: selectTarget.input.value,
        hours: hrs.input.value,
        locked: access.input.value === "password",
      });
    const draw = () => {
      options.replaceChildren();
      footer.replaceChildren();
      const d: Row | undefined = sorted.find(
        (x) => x.ID === selectTarget.input.value,
      );
      if (!d) {
        options.append(
          control("p", "请选择要更新的去向。另建分享会生成新的独立链接。"),
        );
        return;
      }
      const fresh = d.ID === "new",
        locked = access.input.value === "password";
      if (fresh) {
        options.append(access.group);
        if (locked) {
          pw.input.placeholder = "至少 6 位，请与链接分开交付";
          options.append(pw.group);
        }
        options.append(
          period.group,
          ...(period.input.value === "custom" ? [hrs.group] : []),
          control("p", "固定快照 · 修改原文不会改变已分享的内容。"),
        );
      } else {
        options.append(
          control(
            "p",
            audience(d) +
              " · " +
              (d.member ? "保留原链接" : "新增本文") +
              (d.Deadline ? " · " + deadlineText(d.Deadline) : ""),
          ),
        );
        if (d.member?.URL) options.append(this.readLink(d.member.URL));
      }
      const publish = this.button(
        fresh
          ? locked
            ? "创建密码链接"
            : "预览分享"
          : d.member
            ? "更新原链接"
            : "预览并发布",
        async () => {
          remember();
          const target = d.ID;
          const intent: Row = { Target: target, Kind: "doc", Root: id };
          if (fresh) {
            const duration = hrs.input.valueAsNumber;
            if (!Number.isInteger(duration) || duration < 1 || duration > 87600)
              needsAttention(hrs.input, "请输入 1 至 87600 的整数小时。");
            if (locked && pw.input.value.length < 6)
              needsAttention(pw.input, "访问密码至少 6 位。");
            Object.assign(intent, {
              Password: locked ? pw.input.value : "",
              Duration: duration * 3600000,
              Follow: false,
              Single: true,
            });
          }
          const op = uid();
          let task: Row | undefined;
          const verify = () => current() && selectTarget.input.value === target;
          const lock = (b: boolean) => {
            for (const el of main.querySelectorAll<HTMLInputElement>(
              "input,select,button",
            ))
              el.disabled = b;
          };
          lock(true);
          try {
            const checked = await collectOne(this.source, doc, d);
            const snapshot = await client.snapshot();
            sameTarget(d, snapshot, doc);
            ensure(
              verify() && (!fresh || snapshot.New.Epoch === s.New.Epoch),
              "原稿或权限已变化，请刷新后重试。",
            );
            task = await client.stage(intent, [checked.page], op, (t) =>
              this.status(t),
            );
            ensure(
              task.State === "review" &&
                task.Pages?.length === 1 &&
                task.Pages[0].Source === id,
              "预览未完成，请检查原任务。",
            );
            const page = task.Pages[0];
            const stop = async () => {
              let out: Row;
              try {
                out = await client.call({ Action: "cancel", ID: op });
              } catch (err) {
                this.sending.set(key, {
                  id: op,
                  device: client.device,
                  target,
                });
                if (verify()) await this.startPage();
                return false;
              }
              if (out.State === "cancelled") {
                this.sending.delete(key);
                if (verify()) this.status("已取消，本次未发布。");
                return true;
              }
              if (["done", "unchanged"].includes(out.State)) {
                this.completed(key, doc, out, verify());
                if (verify())
                  this.status("后台已处理此稿，无法取消。请核对发布结果。");
                return false;
              }
              this.sending.set(key, { id: op, device: client.device, target });
              if (verify()) await this.startPage();
              return false;
            };
            if (!verify()) {
              await stop();
              return;
            }
            const submit = async () => {
              if (!verify()) return;
              this.sending.set(key, { id: op, device: client.device, target });
              try {
                const out = await verifiedCommit(
                  client,
                  this.source,
                  doc,
                  d,
                  task!,
                  checked.page.ReviewStamp!,
                  verify,
                );
                this.completed(key, doc, out, verify());
              } catch (e: any) {
                if (!client.uncertain.has(op) && e.known !== false) {
                  this.sending.delete(key);
                  throw e;
                }
                if (verify()) await this.startPage();
              }
            };
            if (page.Review) {
              main.hidden = below.hidden = true;
              const review = this.panel("需要作者复核");
              review.append(
                control(
                  "p",
                  "此稿曾撤回或受限，预览已送达后台。请核对范围，在发布记录批准或取消候选。",
                ),
                this.reviewLink("打开发布记录"),
                this.button("核实复核结果", async () => {
                  const result = await client.call({ Action: "query", ID: op });
                  if (["done", "unchanged"].includes(result.State))
                    return this.completed(key, doc, result, verify());
                  if (result.State === "review") {
                    this.status("正在等待作者复核，尚未发布。");
                    return;
                  }
                  if (verify()) {
                    await this.startPage();
                    this.status(
                      stateLabel[result.State] || "请在后台核实原操作。",
                    );
                  }
                }),
                this.button("取消候选", async () => {
                  if (await stop()) {
                    review.remove();
                    main.hidden = below.hidden = false;
                  }
                }),
              );
              this.status("");
              return;
            }
            const reasons = [...checked.warnings];
            if (fresh && !locked)
              reasons.push("任何持有链接的人都能阅读和转发。");
            if (!fresh && !d.member)
              reasons.push("将在此处新增本文，沿用现有访问设置。");
            if (!fresh && d.member && !d.member.URL && d.Status === "live")
              reasons.push("这次更新会重新开放本文。");
            if (page.FileChanges?.length || checked.page.Files.length)
              reasons.push("请核对附件和图片，下载后无法召回。");
            if (checked.risky)
              reasons.push("本文含引用、嵌入或复杂格式，请检查实际显示。");
            if (["移动", "调整顺序"].includes(page.Change))
              reasons.push("目录位置发生变化。");
            if (reasons.length) {
              main.hidden = true;
              below.hidden = true;
              const review = this.panel(
                fresh ? "确认分享范围" : "确认本次变化",
              );
              review.classList.add("lamp-preview");
              if (page.Title !== doc.title)
                review.append(control("h4", "网页标题 · " + page.Title));
              review.append(
                control(
                  "p",
                  display(d) +
                    " · " +
                    (fresh
                      ? (locked ? "密码访问" : "持有链接即可阅读") +
                        " · " +
                        durationText(hrs.input.valueAsNumber)
                      : audience(d)),
                ),
              );
              for (const reason of reasons) review.append(control("p", reason));
              const frame = control("iframe");
              frame.title = "读者预览";
              frame.setAttribute("sandbox", "");
              frame.srcdoc =
                '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; img-src data:; style-src &#39;unsafe-inline&#39;"><style>body{font:15px/1.7 system-ui;overflow-wrap:anywhere;padding:6px;color:#24332f;background:#fff}img{max-width:100%}</style>' +
                page.Preview;
              const back = async () => {
                if (!(await stop())) return;
                review.remove();
                main.hidden = below.hidden = false;
              };
              review.append(
                frame,
                this.button("返回修改", back),
                this.button(
                  fresh && !locked ? "创建分享链接" : "确认发布",
                  submit,
                  true,
                ),
              );
              this.status("");
            } else await submit();
          } catch (e: any) {
            if (!this.sending.has(key) && client.uncertain.has(op)) {
              this.sending.set(key, { id: op, device: client.device, target });
              if (current()) await this.startPage();
              return;
            }
            throw e;
          } finally {
            lock(false);
          }
        },
        true,
      );
      footer.append(
        control("small", s.Name + " · " + new URL(client.base).host),
        publish,
      );
    };
    period.input.onchange = () => {
      if (period.input.value !== "custom") hrs.input.value = period.input.value;
      remember();
      draw();
      if (period.input.value === "custom") hrs.input.focus();
      else period.input.focus();
    };
    selectTarget.input.onchange = access.input.onchange = () => {
      remember();
      draw();
    };
    hrs.input.oninput = remember;
    draw();
  }
  private priorLink(url: string) {
    const box = control("div");
    box.className = "lamp-prior";
    box.append(
      control("span", "已有分享 · 更新需原链接授权"),
      this.readLink(url),
    );
    this.content!.append(box);
  }
  private async resolveSend(key: string, doc: Local, c: Client) {
    const revision = this.revision;
    const op = this.sending.get(key);
    ensure(op);
    const out = await c
      .call({ Action: "query", ID: op.id })
      .catch((err: any) => {
        if (err.status === 404) return { State: "missing" };
        throw err;
      });
    if (revision !== this.revision) return;
    if (["review", "ready", "missing", "conflict"].includes(out.State)) {
      const cancelled = await c.call({ Action: "cancel", ID: op.id });
      if (["done", "unchanged"].includes(cancelled.State))
        return this.completed(key, doc, cancelled, revision === this.revision);
      ensure(
        ["cancelled", "blocked", "conflict"].includes(cancelled.State),
        "原任务仍待核实，请先到后台查看。",
      );
      this.sending.delete(key);
      if (revision !== this.revision) return;
      await this.startPage();
      this.status(
        cancelled.State === "cancelled"
          ? "已取消，本次未发布。"
          : "任务已变化，请在后台核实结果。",
      );
      return;
    }
    this.completed(key, doc, out, true);
  }
  private completed(key: string, doc: Local, out: Row, visible: boolean) {
    this.sending.delete(key);
    ensure(
      ["done", "unchanged"].includes(out.State),
      "原任务未生效，请核对授权后再试。",
    );
    this.sent.set(key, out);
    this.remembered.delete(key);
    if (!visible) return;
    this.reset();
    const result = this.panel(
      out.Available
        ? out.State === "unchanged"
          ? "内容没有变化"
          : "发布成功"
        : "已提交，当前未开放",
    );
    result.className = "lamp-success";
    result.append(control("h2", doc.title));
    this.result(result, out);
    if (!out.Available)
      result.append(
        control("p", "草拟站点请到后台核对并启用。"),
        this.adminLink(),
      );
    result.append(
      this.button("返回原稿", () => this.startPage()),
      this.reviewLink(),
    );
    this.status("");
  }
  private pairPage(r: Row) {
    const c = this.client!;
    const box = this.panel("在后台批准这台设备");
    box.classList.add("lamp-awaiting");
    const approve = this.adminLink("打开同步与设备");
    approve.className = "lamp-primary";
    box.append(
      control("p", r.Platform + " · " + new URL(c.base).host + " · " + r.Name),
      control("strong", "配对码 " + r.Code),
      this.button("复制配对码", async () => {
        await navigator.clipboard.writeText(r.Code);
        this.status("已复制本次配对码。");
      }),
      control(
        "p",
        "请在「同步与设备」输入此码，" +
          when(r.Until) +
          " 前有效。批准后回到这里，不会自动发布。",
      ),
      approve,
      this.button("检查授权", async () => {
        await this.acceptPair();
        await this.startPage();
        if (this.content?.querySelector(".lamp-actions"))
          this.status("已获得授权，尚未发布。");
      }),
      this.button("更换连接", () => this.connection()),
    );
    if (r.requested) {
      const info = control("details");
      info.append(
        control("summary", "核对授权文档"),
        control("p", r.requested),
      );
      box.append(info);
    }
    this.status("");
  }
  private connection(inline = false) {
    if (!inline) this.reset();
    const panel = this.panel(this.approved ? "当前连接" : "连接灯台");
    panel.classList.add("lamp-connection");
    const address = field("管理地址", this.client?.base || this.pref, "url"),
      name = field("设备名称", "思源桌面");
    const settings = control("details");
    settings.append(control("summary", "更换平台或重新配对"));
    const form = this.approved ? settings : panel;
    if (this.client && this.approved) {
      panel.append(
        control("p", new URL(this.client.base).host + " · 已配对"),
        this.adminLink("管理这台设备"),
      );
    }
    form.append(
      address.group,
      name.group,
      control(
        "p",
        "填写自己的灯台网址。仅发送设备名称和本文 ID 用于授权，正文将在你发布时送出。",
      ),
    );
    if (this.client && this.client.device) {
      const session = this.client;
      for (const ID of session.uncertain) {
        panel.append(
          this.button("核实并取消未生效操作 " + ID.slice(0, 8), async () => {
            try {
              const existing = await session.call({ Action: "query", ID });
              if (!["ready", "review", "conflict"].includes(existing.State)) {
                this.result(panel, existing);
                return;
              }
            } catch (err: any) {
              if (err.status !== 404) throw err;
            }
            const r = await session.call({ Action: "cancel", ID });
            this.result(panel, r);
          }),
        );
      }
      panel.append(
        control(
          "p",
          "最近核对 " +
            (this.client.last ? when(this.client.last) : "尚未核验") +
            " · 结果未知时请先核实，勿再次创建链接。",
        ),
        this.button("检查授权与原任务", () => this.startPage(), true),
      );
    }
    form.append(
      this.button(
        this.client ? "重新申请配对" : "申请配对",
        async () => {
          clearInterval(this.interval);
          this.approved = false;
          this.binding.abort();
          this.binding = new AbortController();
          this.sync = undefined;
          const c = (this.client = new Client(
            address.input.value,
            AbortSignal.any([this.lifetime.signal, this.binding.signal]),
          ));
          this.pendingPair = undefined;
          const r = await c.pair(
            name.input.value.trim(),
            this.selected.kind === "doc" ? this.selected.id : "",
          );
          this.pref = c.base;
          try {
            await this.saveData("preferences.json", {
              version: 1,
              base: c.base,
            });
          } catch {
            panel.append(control("p", "偏好保存失败，下次请重新填写地址。"));
          }
          this.reset();
          this.pendingPair = {
            ...r,
            Name: name.input.value.trim(),
            requested: this.selected.kind === "doc" ? this.selected.id : "",
          };
          this.pairPage(this.pendingPair);
        },
        true,
      ),
    );
    if (this.approved) panel.append(settings);
    this.status("");
  }
  private async online() {
    const c = this.client;
    ensure(c, "请先连接发布平台。");
    const s = await c.snapshot();
    ensure(c === this.client);
    if (!this.approved) {
      this.approved = true;
      this.sync = new Sync(c, this.source);
      this.sync.unavailable = () => {
        if (c === this.client && this.content && !this.busy)
          this.disconnected();
      };
      this.interval = window.setInterval(() => {
        if (!this.busy && !this.hostSyncing) void this.sync?.run();
      }, 20000);
    }
    return s;
  }
  private async home() {
    this.reset();
    this.root
      ?.querySelectorAll("nav button")
      .forEach((b, n) => b.setAttribute("aria-current", String(n === 1)));
    if (!this.client) return this.connection();
    const state = await this.online(),
      books = await this.source.books();
    const x = this.selected;
    let missing = false;
    if (x.id && x.kind !== "book") {
      try {
        x.box = (await this.source.locate(x.id)).box;
      } catch {
        missing = true;
        x.id = "";
        if (!books.some((book) => book.id === x.box)) x.box = "";
      }
    }
    const box = select(
      "笔记本",
      books.map((b) => [b.id, b.name]),
      x.box,
    );
    const id = field("当前文档 ID", x.kind === "book" ? "" : x.id);
    const scope = select(
      "发布范围",
      [
        ["doc", "仅当前文档"],
        ["tree", "含子文档"],
        ["book", "整个笔记本"],
      ],
      x.kind,
    );
    const panel = this.panel("批量与多处发布");
    panel.className = "lamp-batch";
    const sourceLabel = control("strong");
    let generation = 0;
    const updateSource = async () => {
      const n = ++generation;
      if (scope.input.value === "book") {
        sourceLabel.textContent =
          box.input.selectedOptions[0]?.textContent || "请选择笔记本";
        return;
      }
      sourceLabel.textContent = "请核对来源文档";
      const doc = await one(this.source, id.input.value.trim()).catch(
        () => null,
      );
      if (n === generation && doc && doc.box === box.input.value)
        sourceLabel.textContent = doc.title;
    };
    const change = control("details");
    change.className = "lamp-change-source";
    change.open = missing || !x.id;
    change.append(control("summary", "切换来源"), box.group, id.group);
    box.input.onchange =
      id.input.onchange =
      scope.input.onchange =
        () => void updateSource();
    panel.append(sourceLabel, change);
    await updateSource();
    panel.append(
      scope.group,
      control(
        "p",
        "批量发布最多 2,000 篇。选择子文档或整本时，请逐篇确认范围。",
      ),
    );
    const targets = this.panel("选择去向");
    targets.className = "lamp-targets";
    const choices: { input: HTMLInputElement; d: Row }[] = [];
    if (
      !state.New?.Members?.length &&
      state.New?.Rights?.includes("create") &&
      state.New.Rights.includes("preview") &&
      state.New.Rights.includes("view")
    ) {
      const opt = checkbox("新建独立分享 · 无需建站");
      targets.append(opt.group);
      opt.input.onchange = () => {
        share.open = opt.input.checked;
      };
      choices.push({
        input: opt.input,
        d: { ID: "new", Name: "新建独立分享" },
      });
    }
    for (const d of state.Dest as Row[]) {
      const member = d.Pages.find((p: Row) => p.Source === x.id);
      const complete =
        !d.Grant.Members?.length &&
        !d.Grant.Roots?.length &&
        !d.Grant.Blocked?.length;
      const can =
        complete &&
        permitted(d, "preview") &&
        (permitted(d, "publish") || permitted(d, "update")) &&
        ["live", "draft"].includes(d.Status);
      const opt = checkbox(
        label(d) +
          (member ? " · 更新本文" : "") +
          (d.Kind === "share"
            ? (d.Protected ? " · 密码访问" : " · 持链接可看") +
              (d.Follow ? " · 跟随来源" : " · 固定快照")
            : d.Status === "draft"
              ? " · 草拟"
              : ""),
      );
      opt.group.dataset.destination = d.ID;
      if (
        state.Dest.filter((item: Row) => label(item) === label(d)).length > 1 &&
        d.URL
      ) {
        const address = control(
          "small",
          new URL(d.URL).host + new URL(d.URL).pathname,
        );
        opt.group.append(address);
      }
      opt.input.disabled = !can;
      targets.append(opt.group);
      if (can) choices.push({ input: opt.input, d });
    }
    if (!choices.length)
      targets.append(
        control(
          "p",
          "单篇授权请用「分享本文」。批量或多处发布需在后台单独授权。",
        ),
      );
    const share = control("details");
    share.open = false;
    share.append(control("summary", "新分享设置 · 仅新建时使用"));
    const password = field(
        state.PasswordDefault
          ? "访问密码（必填）"
          : "访问密码（留空为公开链接）",
        "",
        "password",
      ),
      days = field("生效后小时数", String(state.Days * 24), "number"),
      fixed = field("指定截止（本地时间）", "", "datetime-local"),
      follow = checkbox("跟随来源，默认固定快照"),
      expiry = select("期限", [
        ["duration", "相对时长"],
        ["date", "指定截止"],
        ["forever", "永久有效"],
      ]),
      note = field("后台备注");
    share.append(
      password.group,
      expiry.group,
      days.group,
      fixed.group,
      note.group,
      follow.group,
      control(
        "p",
        "持址者可以转发。密码请另行交付。固定快照不会因改稿、转草稿或源稿删除自动关闭。",
      ),
    );
    if (choices.some((a) => a.d.ID === "new")) targets.append(share);
    targets.append(
      this.button(
        "检查变化与范围",
        async () => {
          const chosen = choices.filter((a) => a.input.checked).map((a) => a.d);
          ensure(chosen.length, "请至少选择一个获准去向。");
          const kind = scope.input.value,
            root = kind === "book" ? box.input.value : id.input.value.trim();
          ensure(
            valid(root) && valid(box.input.value),
            "请选择笔记本并填写正确的文档 ID。",
          );
          const settings: Row = {
            Name: note.input.value,
            Password: password.input.value,
            Follow: follow.input.checked,
            Single: kind === "doc",
          };
          if (chosen.some((d) => d.ID === "new")) {
            ensure(
              !state.PasswordDefault || !!settings.Password,
              "请填写访问密码。",
            );
            if (expiry.input.value === "duration") {
              settings.Duration = Number(days.input.value) * 3600000;
              ensure(
                Number.isSafeInteger(settings.Duration) &&
                  settings.Duration > 0,
                "请输入有效时长。",
              );
            }
            if (expiry.input.value === "date") {
              settings.Deadline = Date.parse(fixed.input.value);
              ensure(settings.Deadline > Date.now(), "请选择未来的截止时间。");
            }
          }
          this.selected = { id: root, kind, box: box.input.value };
          await this.scan(chosen, settings);
        },
        true,
      ),
    );
    this.status(missing ? "原文档不可用，请切换来源。" : "");
  }
  private async fullReview(anchor: HTMLElement) {
    if (
      !(await this.confirmAction(
        "将核对已授权的同步范围，可能更新已批准内容，或关闭已证实失权的同步副本。固定快照不受影响。",
      ))
    )
      return;
    await this.sync?.run();
    const current = await this.online();
    this.content?.querySelector(".lamp-differences")?.remove();
    const detail = control("section");
    detail.className = "lamp-differences";
    const heading = control("h3", "逐处核对结果");
    detail.append(heading);
    this.showComparisons(current, detail, true);
    anchor.after(detail);
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    detail.scrollIntoView({ block: "start" });
    this.status(this.syncSummary());
  }
  private syncSummary() {
    const sync = this.sync;
    if (!sync?.status.startsWith("核对完成"))
      return sync?.status || "尚未核对来源。";
    const count = sync.pending.length + sync.issues.length;
    return count
      ? "核对完成 · " + count + " 项需要处理"
      : sync.queue.size
        ? "核对完成 · " + sync.queue.size + " 项等待稳定"
        : sync.comparisons.length
          ? "核对完成 · 发现 " + sync.comparisons.length + " 处变化"
          : "核对完成，暂无待处理事项。";
  }
  private async scan(targets: Row[], settings: Row, only?: string) {
    const s = await this.online(),
      { id, box, kind } = this.selected;
    if (!only && kind === "tree") {
      for (const target of targets) {
        const current = s.Dest.find((a: Row) => a.ID === target.ID);
        if (
          current?.Scopes?.[id]?.Kind === "doc" &&
          (current.Single || (current.Kind === "share" && !current.Follow))
        ) {
          ensure(
            false,
            "单篇链接和固定快照不能扩展为同根子树。请改选仅当前文档，或另建跟随资料集。",
          );
        }
      }
    }
    const selectedRoot = only || (kind === "book" ? undefined : id);
    const all = await this.source.tree(
        box,
        selectedRoot,
        !only && kind === "tree",
      ),
      rows = all.filter((d) =>
        only
          ? d.id === only
          : kind === "book" ||
            d.id === id ||
            (kind === "tree" && d.ancestors.includes(id)),
      );
    ensure(rows.length, "来源待核实，未撤回任何未确认项。");
    this.reset();
    const panel = this.panel("核对成员 · " + rows.length + " 篇");
    panel.append(
      control(
        "p",
        "只发布勾选的文档。请检查标题、顺序和正文中的个人备注。站点指定顺序优先。",
      ),
    );
    const selected: {
      doc: Local;
      pick: HTMLInputElement;
      order: HTMLInputElement;
      edited: boolean;
    }[] = [];
    const sourceOrder = new Map<string, number>();
    const byID = new Map(all.map((d) => [d.id, d]));
    const expansion = new Map<string, HTMLInputElement>();
    for (const target of targets) {
      const current = s.Dest.find((a: Row) => a.ID === target.ID);
      if (
        kind === "tree" &&
        current?.Scopes?.[id]?.Kind === "doc" &&
        !current.Single &&
        (current.Kind !== "share" || current.Follow)
      ) {
        const opt = checkbox(
          "确认将 " +
            label(current) +
            " 的同根单篇扩展为子树。原自动任务失效，重建基准后切换为手动，未勾选子页仍需核对。",
        );
        panel.append(opt.group);
        expansion.set(target.ID, opt.input);
      }
    }
    const flags = new Map<string, boolean>();
    const preferences: Preferences = new Map();
    const resets = new Map<string, ResetControl>();
    // This state lives only for this review. Every selected destination starts
    // included. A validation failure must never silently prune the batch.
    const included = new Map(
      targets.map((t) => [
        t.ID,
        checkbox("本次包括 " + destinationName(t), true),
      ]),
    );
    const destinationPlan = control("div");
    destinationPlan.className = "lamp-destination-plan";
    const planStatus = control("p");
    planStatus.setAttribute("aria-live", "polite");
    const activeTargets = () =>
      targets.filter((t) => included.get(t.ID)!.input.checked);
    const skippedTargets = () =>
      targets.filter((t) => !included.get(t.ID)!.input.checked);
    const updatePlan = () => {
      const active = activeTargets(),
        skipped = skippedTargets();
      planStatus.textContent = active.length
        ? "将预览 " +
          active.length +
          " 个去向" +
          (skipped.length
            ? " · 本次已跳过 " + skipped.map(destinationName).join("、")
            : "")
        : "已跳过全部去向。请重新勾选至少一个去向。";
      for (const [key, el] of expansion)
        el.disabled = !included.get(key)!.input.checked;
      for (const el of panel.querySelectorAll<HTMLElement>(
        "[data-lamp-destination]",
      )) {
        const dest = el.dataset.lampDestination!;
        el.hidden = !included.get(dest)!.input.checked;
      }
    };
    const skipTarget = (target: Row) => {
      const choice = included.get(target.ID)!;
      choice.input.checked = false;
      this.clearError();
      updatePlan();
      this.status(
        "仅本次跳过 " + destinationName(target) + " 的全部稿件，原有内容不变。",
      );
      const focus = activeTargets().length ? preview : choice.input;
      focus.focus({ preventScroll: true });
      focus.scrollIntoView({ block: "center" });
    };
    destinationPlan.append(
      control("strong", "本次预览去向"),
      control("small", "取消勾选会跳过该去向的全部稿件，不改动它的线上版本。"),
    );
    for (const t of targets) {
      const choice = included.get(t.ID)!;
      choice.input.onchange = () => {
        if (this.busy) {
          choice.input.checked = !choice.input.checked;
          return;
        }
        this.clearError();
        updatePlan();
        this.status(planStatus.textContent || "");
      };
      destinationPlan.append(choice.group);
    }
    destinationPlan.append(planStatus);
    for (const d of rows) {
      try {
        for (const k of [...d.ancestors.slice(1), d.id]) {
          if (flags.has(k)) continue;
          const row = byID.get(k);
          ensure(row);
          const attr = await this.source.attrs(k);
          let allowed = mark(attr) === "clear";
          if (allowed) {
            try {
              reduceSource(await this.source.raw(k));
            } catch {
              allowed = false;
            }
          }
          flags.set(k, allowed);
        }
        if ([...d.ancestors, d.id].some((k) => flags.get(k) === false)) {
          panel.append(
            control("p", d.title + " · 草稿、排除或私密限制，已跳过。"),
          );
          continue;
        }
        const parent = byID.get(d.ancestors.at(-1)!)?.title;
        const pick = checkbox(
          d.title + (parent ? " · " + parent : ""),
          only ? only === d.id : true,
        );
        const line = control("div");
        line.className = "lamp-source-line";
        line.dataset.source = d.id;
        pick.input.title = d.id;
        const order = field("同级序号", String(d.order + 1), "number");
        order.input.min = "1";
        order.input.max = "1000000";
        order.input.step = "1";
        order.input.setAttribute("aria-label", "同级序号 · " + d.title);
        line.append(pick.group);
        if (rows.length > 1) line.append(order.group);
        else
          line.append(
            control(
              "small",
              "已发成员沿用各处原位置，逐篇新增按去向追加到同级末尾。",
            ),
          );
        sourceOrder.set(d.id, d.order);
        await this.dynamicChoices(
          d,
          line,
          preferences,
          resets,
          skipTarget,
          targets.map((t) => s.Dest.find((now: Row) => now.ID === t.ID) || t),
        );
        panel.append(line);
        const selection = {
          doc: d,
          pick: pick.input,
          order: order.input,
          edited: false,
        };
        const markOrder = () => {
          selection.edited = true;
        };
        order.input.oninput = markOrder;
        order.input.onchange = markOrder;
        selected.push(selection);
      } catch {
        panel.append(control("p", d.title + " · 来源待核实，暂停更新。"));
      }
    }
    const summary = field("首篇公开摘要（可选）"),
      tags = field("公开标签（空格分隔）"),
      title = field("首篇公开标题（留空保留原设置）"),
      alias = field("首次发布别名（小写英文、数字、短横线）"),
      cover = checkbox("选择首篇第一张图片作封面");
    const resetTitle = checkbox("恢复随源稿标题"),
      resetSummary = checkbox("清空原摘要"),
      resetTags = checkbox("清空原标签"),
      resetCover = checkbox("清除原封面");
    const clearing = control("details");
    clearing.append(
      control("summary", "明确清除首篇的已有设置"),
      resetTitle.group,
      resetSummary.group,
      resetTags.group,
      resetCover.group,
    );
    panel.append(
      control(
        "p",
        "留空按去向分别沿用已有设置。单篇更新保留原目录、别名和未改的封面。",
      ),
    );
    panel.append(
      title.group,
      alias.group,
      summary.group,
      tags.group,
      cover.group,
    );
    if (targets.some((t) => t.ID !== "new")) panel.append(clearing);
    if (targets.length > 1) panel.append(destinationPlan);
    const preview = this.button(
      "生成各处读者预览",
      async () => {
        const destinations = activeTargets(),
          skipped = skippedTargets();
        if (!destinations.length)
          needsAttention(
            included.get(targets[0].ID)!.input,
            "已跳过全部去向。请重新勾选至少一个去向。",
          );
        for (const target of destinations) {
          const confirmation = expansion.get(target.ID);
          if (confirmation && !confirmation.checked)
            needsAttention(confirmation, "请核对并确认每个扩展的子树范围。");
        }
        const list = selected.filter((a) => a.pick.checked).map((a) => a.doc);
        validateMemberCount(list.length);
        for (const doc of list)
          for (const target of destinations) {
            const reset = resets.get(target.ID + "/" + doc.id);
            if (reset && !reset.input.checked)
              needsAttention(
                reset.input,
                "动态内容待核 · " +
                  destinationName(target) +
                  " · 《" +
                  doc.title +
                  "》。请重新选择并确认" +
                  (targets.length > 1
                    ? "，或仅本次跳过这个去向。"
                    : "，或返回选稿。"),
              );
          }
        for (const input of panel.querySelectorAll<HTMLInputElement>(
          ".lamp-relax input",
        )) {
          const line = input.closest(".lamp-source-line");
          const picked = line?.querySelector<HTMLInputElement>(
            ":scope > .lamp-check input",
          );
          if (picked?.checked && !input.closest("[hidden]") && !input.checked)
            needsAttention(
              input,
              "请逐处确认将必要依赖降为普通引用，或保留原设置。",
            );
        }
        const changedOrder = new Set<string>();
        const orderByID = new Map<string, number>();
        for (const row of selected) {
          if (!row.pick.checked) continue;
          if (!row.order.value || !row.order.checkValidity())
            needsAttention(row.order, "同级序号请填写 1 至 1000000 的整数。");
          orderByID.set(row.doc.id, row.order.valueAsNumber - 1);
          if (row.edited) changedOrder.add(row.doc.id);
        }

        const ids = new Set(list.map((d) => d.id));
        const retainedByTarget = new Map<string, Map<string, string[]>>();
        for (const target of destinations) {
          const byPage = new Map<string, string[]>();
          const dest = s.Dest.find((d: Row) => d.ID === target.ID);
          for (const p of dest?.Pages || [])
            if (ids.has(p.Source) && p.RequiredRefs?.length)
              byPage.set(p.Source, p.RequiredRefs);
          retainedByTarget.set(target.ID, byPage);
        }
        const collectFor = async (target: string) => {
          const retainedRefs = retainedByTarget.get(target)!;
          const prefs = forDestination(preferences, target, ids);
          const pages: Page[] = [],
            warnings: string[] = [];
          for (const doc of list) {
            this.status("读取 " + doc.title);
            const { page, warnings: omitted } = await this.source.collect(
              doc,
              ids,
              prefs,
              retainedRefs.get(doc.id),
            );
            if (omitted.length)
              warnings.push(doc.title + " · " + omitted.join("，"));
            if (resets.get(target + "/" + doc.id)?.input.checked)
              page.Edits!.push("dynamic");
            page.Order = orderByID.get(doc.id)!;
            if (changedOrder.has(doc.id)) page.Edits!.push("order");
            pages.push(page);
          }
          const a = pages[0];
          for (const [key, reset, value] of [
            ["title", resetTitle.input.checked, !!title.input.value],
            ["summary", resetSummary.input.checked, !!summary.input.value],
            ["tags", resetTags.input.checked, !!tags.input.value.trim()],
            ["cover", resetCover.input.checked, cover.input.checked],
          ] as const) {
            if (reset && value)
              needsAttention(
                {
                  title: resetTitle,
                  summary: resetSummary,
                  tags: resetTags,
                  cover: resetCover,
                }[key].input,
                "不能同时设置和清除同一字段。",
              );
            if (reset || value) a.Edits!.push(key);
          }
          if (title.input.value) {
            a.Title = title.input.value;
            a.TitleFixed = true;
          }
          a.Summary = summary.input.value;
          a.Tags = tags.input.value.split(/\s+/).filter(Boolean);
          a.Alias = alias.input.value;
          if (cover.input.checked) {
            const idx = a.Files.findIndex((f) =>
              /\.(png|jpg|jpeg|gif)$/i.test(f.Name),
            );
            if (idx < 0)
              needsAttention(
                cover.input,
                "没有可用的封面图片。请取消封面选项，或先在文档中添加可用图片。",
              );
            a.Cover = String(idx);
          }
          return { pages, warnings, prefs };
        };
        const prepared = new Map<
          string,
          Awaited<ReturnType<typeof collectFor>>
        >();
        // Review every change of a dependency policy before uploading any material.
        for (const t of destinations) forDestination(preferences, t.ID, ids);
        const perTarget =
          [...retainedByTarget.values()].some((v) => v.size) ||
          resets.size > 0 ||
          [...preferences.values()].some(
            (v) => v.byTarget?.size || v.choices?.size,
          );
        for (const t of destinations) {
          if (!perTarget && prepared.size)
            prepared.set(t.ID, prepared.get(destinations[0].ID)!);
          else prepared.set(t.ID, await collectFor(t.ID));
        }
        const parent = uid(),
          children = destinations.map(() => uid());
        if (destinations.length > 1)
          await this.client!.call({
            Action: "group",
            ID: parent,
            Children: children,
          });
        this.reset();
        if (skipped.length)
          this.panel("本次未送稿").append(
            control(
              "p",
              "按你的选择已跳过 " +
                skipped.map(destinationName).join("、") +
                "。未生成候选，线上内容保持不变。",
            ),
          );
        for (const [j, d] of destinations.entries()) {
          const { pages, warnings, prefs } = prepared.get(d.ID)!;
          const intent = {
            Target: d.ID,
            Root: id,
            Kind: kind,
            Expand: expansion.has(d.ID),
            Parent: destinations.length > 1 ? parent : "",
            ...(d.ID === "new" ? settings : {}),
          };
          const display = d.ID === "new" ? "新建独立分享" : label(d);
          try {
            const task = await this.client!.stage(
              intent,
              pages,
              children[j],
              (t) => this.status(t),
            );
            this.showCandidate({
              task,
              pages,
              intent,
              display,
              sourceOrder,
              selectedRoot,
              preferences: prefs,
              retainedRefs: retainedByTarget.get(d.ID)!,
              warnings,
            });
          } catch (e: any) {
            this.panel(display + " · 未完成").append(
              control("p", e.message),
              this.button("重查原操作", () => this.tasks()),
            );
          }
        }
        this.status("逐处核对后确认。关闭窗口不会取消已经送达的候选。");
        const heading = this.content?.querySelector("h3");
        if (heading) {
          heading.tabIndex = -1;
          heading.focus({ preventScroll: true });
          heading.scrollIntoView({ block: "center" });
        }
      },
      true,
    );
    preview.classList.add("lamp-generate");
    panel.append(preview);
    updatePlan();
    this.status(
      "可选 " +
        selected.length +
        " 篇，已排除或待核 " +
        (rows.length - selected.length) +
        " 篇。",
    );
  }
  private async dynamicChoices(
    doc: Local,
    panel: HTMLElement,
    preferences: Preferences,
    resets: Map<string, ResetControl>,
    skipTarget: (target: Row) => void,
    targets: Row[],
  ) {
    const raw = await this.source.raw(doc.id);
    const areas = await inspectAreas(this.source, doc.id, raw);
    const defaults = new Map<string, Preferences>();
    for (const target of targets) {
      const prior = target.Pages?.find((p: Row) => p.Source === doc.id);
      const restored = await restoreChoices(areas, prior);
      defaults.set(target.ID, restored.prefs);
      if (restored.unresolved) {
        const issue = control("div");
        issue.className = "lamp-recovery";
        issue.dataset.lampDestination = target.ID;
        const reset = checkbox(
          "我确认在本处重新选择，未重新确认的部分将被省略。",
        );
        issue.append(
          control("strong", destinationName(target) + " · 动态内容待核"),
          control(
            "p",
            "原有选格或说明无法完整恢复。请核对下方可选内容，再确认替换。",
          ),
          reset.group,
        );
        reset.input.onchange = () => {
          this.clearError();
          this.status(
            reset.input.checked
              ? "请逐项核对本处的选格和说明。"
              : "动态内容待核，原版保持不变。",
          );
        };
        resets.set(target.ID + "/" + doc.id, {
          input: reset.input,
        });
        if (targets.length > 1)
          issue.append(
            this.button("本次跳过这个去向", () => skipTarget(target)),
          );
        panel.append(issue);
      }
    }
    for (const area of areas) {
      const details = control("details");
      details.className = "lamp-dynamic";
      details.append(
        control("summary", area.label + " · " + doc.title + "（本机审阅）"),
        control("p", area.detail),
      );
      const choice: Choice = {
        digest: await areaDigest(area),
        checked: new Set<string>(),
        alternative: "",
        required: false,
      };
      preferences.set(area.key, choice);
      if ((area.kind === "query" || area.kind === "reference") && area.source) {
        const identity = await hash("relation:" + area.source);
        choice.byTarget = new Map();
        for (const target of targets) {
          const prior = target.Pages?.find((p: Row) => p.Source === doc.id);
          const previous = prior?.RequiredRefs?.includes(identity) === true;
          const policy = { previous, required: previous, confirmed: false };
          choice.byTarget.set(target.ID, policy);
          const title = target.ID === "new" ? "新分享" : label(target);
          const required = checkbox(
            title +
              " · 设为必要依赖。所指版本变化或失权时，暂停本页，重新预览后由作者确认复开。",
            previous,
          );
          const relax = checkbox(
            "确认在 " +
              title +
              " 将必要依赖降为普通引用。目标关闭后，本页其他内容将继续可读。",
          );
          relax.group.hidden = true;
          relax.group.classList.add("lamp-relax");
          required.input.onchange = () => {
            policy.required = required.input.checked;
            relax.group.hidden = !previous || policy.required;
            relax.input.checked = policy.confirmed = false;
          };
          relax.input.onchange = () => {
            policy.confirmed = relax.input.checked;
          };
          const relation = control("div");
          relation.dataset.lampDestination = target.ID;
          relation.append(required.group);
          if (previous) relation.append(relax.group);
          details.append(relation);
        }
      } else {
        choice.choices = new Map();
        for (const target of targets) {
          const saved = defaults.get(target.ID)?.get(area.key);
          const scoped: Choice = saved || {
            digest: choice.digest,
            checked: new Set(),
            alternative: "",
          };
          choice.choices.set(target.ID, scoped);
          const heading = target.ID === "new" ? "新分享" : label(target);
          const group = control("div");
          group.className = "lamp-destination-choice";
          group.dataset.lampDestination = target.ID;
          group.append(
            control("strong", heading + (saved ? " · 已沿用本处原选择" : "")),
          );
          details.append(group);
          if (area.cells?.length) {
            const count = control(
              "p",
              "已选 " +
                scoped.checked.size +
                " 格。只有勾选的值与列名将进入发送预览。",
            );
            group.append(count);
            const rows = new Map<string, HTMLElement>();
            for (const cell of area.cells) {
              if (!rows.has(cell.item)) {
                const fieldset = control("fieldset");
                fieldset.append(
                  control("legend", "第 " + (rows.size + 1) + " 行"),
                );
                rows.set(cell.item, fieldset);
                group.append(fieldset);
              }
              const pick = checkbox(
                cell.heading + " · " + cell.value,
                scoped.checked.has(cell.id),
              );
              pick.input.onchange = () => {
                scoped.edited = true;
                if (pick.input.checked) scoped.checked.add(cell.id);
                else scoped.checked.delete(cell.id);
                count.textContent =
                  "已选 " + scoped.checked.size + " 格。未选内容不发送。";
              };
              rows.get(cell.item)!.append(pick.group);
            }
          } else if (
            area.kind !== "table" &&
            !(area.kind === "query" && area.source)
          ) {
            const alt = field("公开说明（留空省略）", scoped.alternative);
            alt.input.maxLength = 240;
            alt.input.oninput = () => {
              scoped.alternative = alt.input.value.trim();
              scoped.edited = true;
            };
            group.append(alt.group);
            if (area.suggestion) {
              const suggestion = area.suggestion;
              group.append(
                control("p", "待核对的文字 · " + suggestion),
                this.button("采用这段说明", () => {
                  alt.input.value = suggestion;
                  scoped.alternative = suggestion;
                  scoped.edited = true;
                  this.status("仅采用此段文字，原始表达式不会发送。");
                }),
              );
            }
          }
        }
      }
      panel.append(details);
    }
  }
  private showCandidate({
    task,
    pages,
    intent,
    display,
    sourceOrder,
    selectedRoot,
    preferences,
    retainedRefs,
    warnings,
  }: Candidate) {
    const panel = this.panel(display + " · " + task.Pages.length + " 篇");
    panel.append(
      control(
        "p",
        (task.Protected ? "密码保护" : "按本处访问条件") +
          " · " +
          (task.Duration
            ? "生效后 " + task.Duration / 3600000 + " 小时"
            : task.Deadline
              ? "截止 " + when(task.Deadline)
              : "无时间截止") +
          " · " +
          (task.Follow
            ? "跟随来源"
            : intent.Target === "new"
              ? "固定快照"
              : "保留原设置"),
      ),
    );
    if (task.Expand)
      panel.append(
        control("strong", "本次将扩展为同根子树，重建基准并暂停原自动任务。"),
      );
    if (warnings.length) {
      const details = control("details");
      details.open = true;
      details.append(
        control("summary", "省略内容 · " + warnings.length + " 篇"),
      );
      for (const warning of warnings) details.append(control("p", warning));
      panel.append(details);
    }
    for (const p of task.Pages) {
      panel.append(
        control(
          "h4",
          p.Title +
            " · " +
            p.Alias +
            " · " +
            (p.Change || "候选") +
            " v" +
            p.Version,
        ),
        control(
          "small",
          (p.ManualOrder ? "站点已固定顺序" : "同级序号") +
            " · " +
            (p.Order + 1),
        ),
        control("p", p.Summary || ""),
        control(
          "p",
          "引用 " +
            p.References +
            " · 静态表格 " +
            (p.TableCount || 0) +
            " · 附件 " +
            (p.Assets?.join("、") || "无"),
        ),
      );
      for (const rel of p.Relationships || []) {
        panel.append(
          control(
            rel.Downgraded ? "strong" : "p",
            "引用 " +
              rel.Number +
              " · " +
              (rel.Block ? "块" : "文档") +
              "「" +
              rel.Title +
              "」" +
              (rel.Version ? " v" + rel.Version : "") +
              " · " +
              (rel.Required
                ? "必要依赖，目标失权后暂关本页"
                : rel.Downgraded
                  ? "已确认降为普通引用，目标关闭后本页其他内容继续可读"
                  : "普通引用，目标关闭后仅剥离引用"),
          ),
        );
      }
      if (p.PreviousFiles)
        panel.append(
          control("p", "原附件 · " + (p.PreviousFiles.join("、") || "无")),
        );
      for (const delta of p.FileChanges || [])
        panel.append(control("strong", delta));
      if (p.Tags?.length)
        panel.append(control("p", "公开标签 · " + p.Tags.join("、")));
      if (p.Cover !== "")
        panel.append(control("p", "封面 · " + p.Assets?.[Number(p.Cover)]));
      if (p.BodyChanged !== undefined)
        panel.append(
          control("small", p.BodyChanged ? "正文有变化" : "正文未改"),
        );
      if (p.Review)
        panel.append(
          control(
            "strong",
            p.Hold
              ? "依赖或来源已被暂关，请在后台复核安全预览。"
              : "曾全撤，请由作者在 Web 后台复核新副本。",
          ),
        );
      for (const [key, text] of [
        ["Before", "原版"],
        ["Preview", "本次预览"],
      ]) {
        if (p[key] == null) continue;
        const fold = control("details");
        fold.open = key === "Preview";
        fold.append(control("summary", text));
        const frame = control("iframe");
        frame.title = text;
        frame.setAttribute("sandbox", "");
        frame.srcdoc =
          '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src &apos;none&apos;; img-src data:; style-src &apos;unsafe-inline&apos;"><style>body{font:15px/1.8 system-ui;overflow-wrap:anywhere;background:white;color:#22332e;margin:18px 22px}img{max-width:100%}pre,.scroll{overflow:auto}table{border-collapse:collapse;width:100%}td,th{padding:7px 12px;text-align:left;border:1px solid #d4e0db}th{background:#e9f3eb}h2,h3{line-height:1.35}</style>' +
          p[key];
        fold.append(frame);
        panel.append(fold);
      }
    }
    panel.append(
      this.button("取消此处候选", async () => {
        const r = await this.client!.call({ Action: "cancel", ID: task.ID });
        panel.replaceChildren(control("p", stateLabel[r.State] || "待核实"));
        this.status("已核对原任务。");
      }),
      this.button(
        "确认发布到此处",
        async () => {
          const { box } = this.selected;
          try {
            const now = await this.source.tree(
              box,
              selectedRoot,
              intent.Kind === "tree" && selectedRoot === intent.Root,
            );
            for (const p of pages) {
              const d = now.find((a) => a.id === p.Source);
              ensure(d);
              ensure(
                d.order === sourceOrder.get(p.Source),
                "目录顺序已变，请重新预览。",
              );
              for (const k of [...d.ancestors.slice(1), d.id])
                ensure(
                  mark(await this.source.attrs(k)) === "clear",
                  "祖先状态已变化，请重新检查。",
                );
              const current = await this.source.collect(
                d,
                new Set(pages.map((a) => a.Source)),
                preferences,
                retainedRefs.get(p.Source),
              );
              ensure(
                current.page.Stamp === p.Stamp &&
                  current.page.ReviewStamp === p.ReviewStamp,
                "内容或附件已变，请取消此候选后重新预览。",
              );
            }
          } catch (error) {
            await this.client!.call({ Action: "cancel", ID: task.ID });
            panel.replaceChildren(
              control("p", display + " · 原候选已取消。"),
              this.button("重新核对", () => this.home()),
            );
            throw error;
          }
          const r = await this.client!.call({
            Action: "commit",
            ID: task.ID,
            Confirm: task.Confirm,
          });
          panel.replaceChildren(control("h3", display));
          this.result(panel, r);
          this.status("已核对本处结果。");
        },
        true,
      ),
    );
  }
  private result(box: HTMLElement, r: Row) {
    box.append(
      control(
        "p",
        (stateLabel[r.State] || "待核实") +
          (r.Effective ? " · " + when(r.Effective) : "") +
          (r.State === "done" && !r.Available ? " · 当前未开放" : ""),
      ),
    );
    if (r.Available && r.URL) {
      const url = control("input");
      url.type = "text";
      url.readOnly = true;
      url.value = r.URL;
      url.className = "lamp-url";
      url.setAttribute("aria-label", "分享链接");
      url.onclick = () => url.select();
      box.append(
        ...(box.classList.contains("lamp-record")
          ? []
          : [url, control("p", deadlineText(r.Deadline))]),
        this.readLink(r.URL),
        this.button(
          "复制链接",
          async () => {
            await navigator.clipboard.writeText(r.URL);
            this.status("已复制链接，不含密码。");
          },
          box.classList.contains("lamp-success"),
        ),
      );
    }
  }
  private paginate<T>(
    parent: HTMLElement,
    entries: T[],
    render: (entry: T, index: number) => HTMLElement,
  ) {
    const size = 25,
      total = Math.ceil(entries.length / size);
    const region = control("div"),
      list = control("div");
    region.className = "lamp-pager";
    list.className = "lamp-rows";
    let page = 0;
    const show = (next: number, focus = true) => {
      page = Math.min(Math.max(next, 0), total - 1);
      const start = page * size,
        end = Math.min(start + size, entries.length);
      const previous = this.button("上一页", () => show(page - 1)),
        after = this.button("下一页", () => show(page + 1));
      previous.disabled = page === 0;
      after.disabled = page + 1 >= total;
      const heading = control(
        "strong",
        "第 " +
          (page + 1) +
          " / " +
          total +
          " 页 · " +
          (start + 1) +
          "–" +
          end +
          " / " +
          entries.length,
      );
      heading.tabIndex = -1;
      heading.setAttribute("aria-live", "polite");
      const jump = select(
        "跳至",
        Array.from({ length: total }, (_, i) => [
          String(i),
          "第 " + (i + 1) + " 页",
        ]),
        String(page),
      );
      jump.input.onchange = () => show(Number(jump.input.value));
      region.replaceChildren(heading, previous, after, jump.group);
      region.hidden = total <= 1;
      list.replaceChildren(
        ...entries
          .slice(start, end)
          .map((entry, j) => render(entry, start + j)),
      );
      if (focus) heading.focus();
    };
    parent.append(region, list);
    if (entries.length) show(0, false);
  }
  private showComparisons(s: Row, container: HTMLElement, open = false) {
    const visible = (this.sync?.comparisons || []).flatMap((diff) => {
      const d = s.Dest.find((a: Row) => a.ID === diff.target);
      if (
        !d ||
        !permitted(d, "preview") ||
        d.Grant?.Members?.length ||
        d.Grant?.Roots?.length ||
        d.Grant?.Blocked?.length ||
        !d.Pages.some((a: Row) => a.Source === diff.source)
      )
        return [];
      return [{ d, diff }];
    });
    if (!visible.length) {
      if (open)
        container.append(
          control(
            "p",
            "本次未发现可列出的差异。读取失败、空稿和未确认项请在「任务与同步」逐篇核对。",
          ),
        );
      return;
    }
    const details = control("details");
    details.open = open;
    details.className = "lamp-dynamic lamp-changes";
    details.append(control("summary", "来源差异 · " + visible.length + " 项"));
    this.paginate(details, visible, ({ d, diff }) => {
      const row = control("div");
      row.className = "lamp-waiting";
      const text = control("div");
      text.append(control("strong", diff.title), control("small", label(d)));
      for (const detail of diff.details) text.append(control("p", detail));
      row.append(text);
      if (permitted(d, "update"))
        row.append(
          this.button("核对本处这一篇", async () => {
            const { box } = await this.source.locate(diff.source);
            this.selected = { id: diff.source, kind: "doc", box };
            await this.scan([d], {});
          }),
        );
      return row;
    });
    container.append(details);
  }
  private async tasks() {
    this.reset();
    if (!this.client) return this.connection();
    const c = this.client,
      s = await this.online();
    const syncPanel = control("details");
    syncPanel.className = "lamp-sync-options";
    syncPanel.append(
      control("summary", "同步管理"),
      control("p", this.sync!.status),
      control(
        "p",
        "核对会推进自动更新，并可能关闭已确认失权的同步副本。固定快照不受影响。",
      ),
      this.button("完整核对已发布来源", () => this.fullReview(syncPanel)),
    );
    this.content!.append(syncPanel);
    const todo = this.panel("待处理与发布记录");
    todo.classList.add("lamp-history");
    for (const o of s.Operations.filter(
      (op: Row) => op.State === "requested",
    )) {
      todo.append(
        control("p", "作者请求重新核对已发布的原文"),
        this.button("回到此文检查", async () => {
          this.selected = { id: o.Sources[0], kind: "doc", box: "" };
          await this.home();
        }),
      );
    }
    const timers = control("div");
    const renderTimers = () => {
      timers.replaceChildren();
      for (const task of this.sync?.queue.values() || []) {
        const dest = s.Dest.find((d: Row) => d.ID === task.target);
        if (!dest || !permitted(dest, "preview")) continue;
        const left = Math.max(
          0,
          Math.ceil((task.at + 60000 - Date.now()) / 1000),
        );
        timers.append(
          control(
            "p",
            label(dest) +
              " · " +
              task.title +
              " · " +
              (left
                ? "稳定期还需 " + left + " 秒"
                : "等待下一次保存状态和权限核对"),
          ),
        );
      }
    };
    renderTimers();
    todo.append(timers);
    this.countdown = window.setInterval(renderTimers, 1000);
    this.showComparisons(s, todo);
    const pending = (this.sync?.pending || []).flatMap((item) => {
      const dest = s.Dest.find((d: Row) => d.ID === item.target);
      if (
        !dest ||
        !permitted(dest, "publish") ||
        !permitted(dest, "preview") ||
        dest.Single ||
        (dest.Kind === "share" && !dest.Follow) ||
        dest.Grant.Members?.length ||
        dest.Grant.Roots?.length ||
        dest.Grant.Blocked?.length ||
        !dest.Scopes?.[item.root] ||
        dest.Scopes[item.root].Kind !== item.kind
      )
        return [];
      return [{ item, dest }];
    });
    if (pending.length) {
      const waiting = control("details");
      waiting.className = "lamp-dynamic lamp-pending";
      waiting.append(
        control("summary", "新增或移入待确认 · " + pending.length + " 篇"),
      );
      this.paginate(waiting, pending, ({ item, dest }, index) => {
        const row = control("div");
        row.className = "lamp-waiting";
        const text = control("div");
        text.append(
          control("strong", index + 1 + " · " + item.source.title),
          control("small", label(dest)),
          control("p", item.reason || "需要逐篇核对"),
        );
        row.append(
          text,
          this.button("核对这一篇", async () => {
            this.selected = {
              id: item.root,
              box: item.source.box,
              kind: item.kind,
            };
            await this.scan([dest], {}, item.source.id);
          }),
        );
        return row;
      });
      todo.append(waiting);
    }
    for (const issue of this.sync?.issues || []) {
      const destination = s.Dest.find((d: Row) => d.ID === issue.Target);
      const doc = destination?.Pages.find(
        (a: Row) => a.Source === issue.Source,
      );
      if (!doc || !permitted(destination, "preview")) continue;
      if (issue.Reason === "missing") {
        const link = control("a", "打开后台发布记录，核对并撤回");
        link.href = c.base + "admin/#review";
        link.target = "_blank";
        link.rel = "noreferrer noopener";
        todo.append(link);
      }
      const reasons: Row = {
        missing:
          "来源待核实，线上最后一版仍可能可读。请确认笔记本和历史状态，或在后台仅撤同步副本、撤回全部去向。",
        asset: "附件新增、改名或替换，需要重新审阅。",
        complex: "包含引用或动态内容，请检查批准范围。",
        changed: "内容已变化，需要人工审阅。",
        empty: "空白正文未发布，原版本仍可读。请补写后重新核对。",
        restricted: "来源受限，请核对排除规则和观察授权。",
        conflict: "基准已变化，请重新预览。",
      };
      todo.append(
        control(
          "p",
          label(destination) +
            " / " +
            doc.Title +
            " · " +
            reasons[issue.Reason],
        ),
        this.button("核对此文", async () => {
          this.selected = { id: doc.Source, box: "", kind: "doc" };
          await this.home();
        }),
      );
    }
    const operations = new Set([
      ...c.record.keys(),
      ...s.Operations.filter((o: Row) => o.State !== "requested").map(
        (o: Row) => o.ID,
      ),
    ]);
    if (!operations.size)
      todo.append(control("p", "本设备获准范围内暂无记录。"));
    for (const ID of [...operations].reverse().slice(0, 50)) {
      try {
        const r = await c.call({ Action: "query", ID });
        if (r.State === "group") continue;
        const item = control("div");
        item.className = "lamp-record";
        const history = c.record.get(ID);
        const destination = s.Dest.find((a: Row) => a.ID === r.Target);
        const title =
          history?.title ||
          (destination?.Single ? destination.Pages?.[0]?.Title : "");
        item.append(
          control(
            "strong",
            [
              history?.change ||
                (r.Action === "begin" ? "发布任务" : "操作记录"),
              title || destination?.Name || "独立分享",
            ].join(" · "),
          ),
        );
        this.result(item, r);
        const meta = control("details");
        meta.append(
          control("summary", "任务详情"),
          control("small", "操作号 " + ID),
        );
        item.append(meta);
        if (["ready", "review", "conflict"].includes(r.State))
          item.append(
            this.button("按原号取消", async () => {
              await c.call({ Action: "cancel", ID });
              await this.tasks();
            }),
          );
        todo.append(item);
      } catch {
        todo.append(control("p", "该操作不可用，请在后台核对。"));
      }
    }
    for (const d of s.Dest as Row[]) {
      const section = this.panel(label(d));
      section.classList.add("lamp-management");
      section.append(
        control(
          "p",
          "已发 " +
            d.Pages.length +
            " 篇 · " +
            (d.Kind === "share" ? (d.Follow ? "跟随" : "固定") : "站点"),
        ),
      );
      if (
        d.Grant.Members?.length ||
        d.Grant.Roots?.length ||
        d.Grant.Blocked?.length ||
        !permitted(d, "preview")
      ) {
        section.append(
          control("p", "仅可查看获准成员，完整核对与变更请到后台。"),
        );
        continue;
      }
      const command = async (action: string, extra: Row) => {
        await c.call({
          Action: action,
          Target: d.ID,
          Revision: d.Revision,
          ID: uid(),
          ...extra,
        });
        await this.tasks();
      };
      for (const sc of Object.values(d.Scopes || {}) as Row[]) {
        section.append(
          control(
            "p",
            (d.Pages.find((p: Row) => p.Source === sc.Root)?.Title ||
              "此范围") +
              " · " +
              (
                {
                  manual: "已暂停 / 手动",
                  members: "自动更新成员",
                  all: "仅自动纳入有可靠创建回执的新稿",
                } as Row
              )[sc.Mode],
          ),
        );
        if (
          permitted(d, "sync") &&
          permitted(d, "update") &&
          (!sc.Owner || sc.Owner === c.device) &&
          !(d.Kind === "share" && !d.Follow)
        ) {
          if (
            sc.Mode === "all" &&
            sc.Kind !== "doc" &&
            sc.Owner === c.device &&
            permitted(d, "publish") &&
            !d.Single
          ) {
            const create = control("details");
            create.className = "lamp-dynamic";
            const title = field("新文档标题"),
              grant = checkbox(
                "我确认在上方根下创建一篇空白思源文档。保存非空普通正文并稳定至少 60 秒，创建回执、位置、负责人、观察与发布权限均核实后，才会自动发布到这一个去向。",
              );
            create.append(
              control("summary", "新建同步稿"),
              control(
                "p",
                "目标 " +
                  label(d) +
                  " · " +
                  sc.Root +
                  "。只有此按钮会创建空白文档，不会改写已有笔记。普通新增、移入与恢复的文档仍须确认。",
              ),
              title.group,
              grant.group,
              this.button(
                "在思源创建并打开",
                async () => {
                  ensure(grant.input.checked, "请先核对并确认创建范围。");
                  grant.input.checked = false;
                  const created = await createForScope(
                    this.sync!,
                    d,
                    sc,
                    title.input.value.trim(),
                    () => (window as any).Lute.NewNodeID(),
                  );
                  const opened = await openTab({
                    app: this.app,
                    doc: { id: created },
                    removeCurrentTab: false,
                  });
                  if (opened) this.modal?.destroy();
                  else this.status("已创建，请在思源打开 " + created + "。");
                },
                true,
              ),
            );
            section.append(create);
          }
          for (const [mode, text] of [
            ["manual", "暂停自动同步"],
            ["members", "自动更新已确认成员"],
            ["all", "仅自动纳入有可靠创建回执的新稿"],
          ]) {
            if (
              mode === "all" &&
              (sc.Kind === "doc" || d.Single || !permitted(d, "publish"))
            )
              continue;
            section.append(
              this.button(text, async () => {
                if (
                  mode !== "manual" &&
                  !(await this.confirmAction(
                    "确认已核对根范围和基准？普通正文里的私人备注可能自动发出。无法证实新建的文档仍待审。",
                  ))
                )
                  return;
                await command("sync", {
                  Mode: mode,
                  Owner: c.device,
                  Root: sc.Root,
                });
              }),
            );
          }
        }
      }
      if (permitted(d, d.Kind === "share" ? "remove" : "withdraw")) {
        const picks = d.Pages.map((p: Row) => {
          const v = checkbox(p.Title + " · v" + p.Version);
          section.append(v.group);
          return { input: v.input, id: p.Source };
        });
        section.append(
          this.button("只撤此处所选", async () => {
            const Sources = picks
              .filter((v: Row) => v.input.checked)
              .map((v: Row) => v.id);
            ensure(Sources.length, "请先选择成员。");
            const last = Sources.length === picks.length && d.Kind === "share";
            if (
              await this.confirmAction(
                "移除 " +
                  Sources.length +
                  " 篇，剩余 " +
                  (picks.length - Sources.length) +
                  " 篇。" +
                  (last ? "将撤销整条分享。" : "") +
                  "已保存材料无法召回。",
              )
            )
              await command("remove", { Sources, Terminate: last });
          }),
        );
      }
      if (
        d.Kind === "share" &&
        d.Status === "live" &&
        d.Pages.length &&
        permitted(d, "update")
      ) {
        const canClear = permitted(d, "remove") && permitted(d, "revoke");
        if (!canClear)
          section.append(
            control(
              "p",
              "更新清空还需移除成员和整链撤销权。请转作者后台处理。",
            ),
          );
        else
          section.append(
            this.button("更新此链接并清空", async () => {
              const root = d.Pages[0].Root,
                kind = d.Scopes?.[root]?.Kind || "doc";
              if (
                !(await this.confirmAction(
                  "更新将移除本链接全部 " +
                    d.Pages.length +
                    " 篇并撤销整链，旧地址与附件立即失效。继续核对？",
                ))
              )
                return;
              const staged = await c.stage(
                {
                  Target: d.ID,
                  Root: root,
                  Kind: kind,
                  Remove: d.Pages.map((p: Row) => p.Source),
                  Terminate: true,
                },
                [],
              );
              if (
                !(await this.confirmAction(
                  "最终确认撤销整条分享？移除 " +
                    staged.Remove.length +
                    " 篇，剩余 0 篇。取消将保留原链接。",
                ))
              ) {
                await c.call({ Action: "cancel", ID: staged.ID });
                this.status("已取消清空，原分享保持不变。");
                return;
              }
              await c.call({
                Action: "commit",
                ID: staged.ID,
                Confirm: staged.Confirm,
              });
              await this.tasks();
            }),
          );
      }
      if (d.Kind === "share" && permitted(d, "protect")) {
        const pw = field("新的访问密码", "", "password"),
          end = field("截止时间（本地）", "", "datetime-local");
        section.append(
          pw.group,
          this.button("更换密码", async () => {
            if (await this.confirmAction("原地址和期限不变，旧验证失效。"))
              await command("protect", {
                Mode: "password",
                Password: pw.input.value,
              });
          }),
          end.group,
          this.button("修改截止时间", async () => {
            const Deadline = Date.parse(end.input.value);
            ensure(Deadline > 0, "请选择截止时间。");
            const Terminate = Deadline <= Date.now();
            if (
              await this.confirmAction(
                Terminate
                  ? "将立即到期，原链接不可恢复。"
                  : "确认改至 " + when(Deadline) + "？延期会扩大访问。",
              )
            )
              await command("protect", {
                Deadline,
                Mode: "deadline",
                Extend: true,
                Terminate,
              });
          }),
        );
      }
      if (d.Kind === "share" && permitted(d, "revoke"))
        section.append(
          this.button("撤销整条分享", async () => {
            if (
              await this.confirmAction(
                "整条分享及所有成员地址将失效，确认撤销？",
              )
            )
              await command("revoke", { Terminate: true });
          }),
        );
    }
    this.status(this.syncSummary());
  }
}
