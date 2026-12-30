import { Plugin, Dialog, getActiveEditor, openTab } from "siyuan";
import { createForScope } from "./new-document.ts";
import { Client, Sync, hint, uid } from "./client.ts";
import {
  Source,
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
const when = (t: number) => (t ? new Date(t).toLocaleString("zh-CN") : "永久");
const label = (d: Row) =>
  (({ wiki: "知识库", manual: "手册", blog: "博客", share: "分享" }) as Row)[
    d.Kind
  ] +
  " · " +
  d.Name +
  " · " +
  d.ID.slice(0, 7);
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
      this.connection();
      this.status("已离线，仅保留本机未决操作。恢复后请先核对原结果。");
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
    this.busy = true;
    this.clearError();
    this.status("正在核对…");
    try {
      await fn();
    } catch (e: any) {
      if (this.lifetime.signal.aborted) return;
      if (
        (!e.known &&
          this.client &&
          /连接中断|Failed to fetch|NetworkError|超时/.test(e.message)) ||
        e.status === 401
      ) {
        this.content?.replaceChildren();
        this.connection();
      }
      this.showError(
        e.name === "Error" ? e.message : "来源或网络待核实，请重新检查。",
        e.reviewField,
      );
    } finally {
      this.busy = false;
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
          book ? "book" : "tree",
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
    this.modal = new Dialog({
      title: "灯台 · 发布与分享",
      content: '<div class="lantern-panel"></div>',
      width: "820px",
      height: "min(760px, 88vh)",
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
      this.button("选稿与发布", () => this.home()),
      this.button("任务与同步", () => this.tasks()),
      this.button("连接平台", () => this.connection()),
    );
    this.root.append(top, control("small", hint), this.msg, main);
    this.content = main;
    void this.safe(() => (this.approved ? this.home() : this.connection()));
  }
  private connection() {
    this.reset();
    const panel = this.panel("连接一个发布平台");
    const address = field("管理地址", this.client?.base || this.pref, "url"),
      name = field("设备名称", "思源桌面");
    panel.append(
      address.group,
      name.group,
      control(
        "p",
        "请确认地址属于你的平台。配对证明仅保存在当前会话中，重启或重新绑定需重新审批。",
      ),
    );
    if (this.client) {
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
        this.button("检查授权与原任务", () => this.home(), true),
      );
    }
    panel.append(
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
          const r = await c.pair(name.input.value.trim());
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
          const next = this.panel("核对 " + r.Platform);
          next.append(
            control(
              "p",
              c.base +
                " · " +
                name.input.value +
                " · " +
                when(r.Until) +
                " 前有效",
            ),
            control("strong", "配对码 " + r.Code),
            control(
              "p",
              "请在独立后台「同步与设备」批准本次配对并设置授权，再检查结果。",
            ),
            this.button("检查授权", () => this.home(), true),
          );
        },
        true,
      ),
    );
  }
  private async online() {
    const c = this.client;
    ensure(c, "请先连接发布平台。");
    const s = await c.reconcile();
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
    const panel = this.panel("1　选择来源");
    panel.append(
      box.group,
      id.group,
      scope.group,
      control(
        "p",
        "一次最多提交 2,000 篇，请按子树分批选择。检查会先关闭已可靠确认失权的同步副本，包括未勾选项。读取失败不会推断删除。",
      ),
    );
    const targets = this.panel("2　选择去向");
    const choices: { input: HTMLInputElement; d: Row }[] = [];
    if (
      state.New?.Rights?.includes("create") &&
      state.New.Rights.includes("preview") &&
      state.New.Rights.includes("view")
    ) {
      const opt = checkbox("新建独立分享 · 无需建站");
      targets.append(opt.group);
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
          (member
            ? " · v" + member.Version + " · " + when(member.Updated)
            : "") +
          (d.Kind === "share"
            ? " · " + (d.Protected ? "密码" : "公开") + " · " + when(d.Deadline)
            : d.Status === "draft"
              ? " · 草拟"
              : ""),
      );
      opt.input.disabled = !can;
      targets.append(opt.group);
      if (can) choices.push({ input: opt.input, d });
    }
    if (!choices.length)
      targets.append(
        control(
          "p",
          "本设备获准范围内暂无记录。请在后台授予查看、预览及相应发布权。",
        ),
      );
    const share = control("details");
    share.open = true;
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
      this.button("完整核对已发布来源", async () => {
        await this.sync?.run();
        const current = await this.online();
        this.content?.querySelector(".lamp-differences")?.remove();
        const detail = control("section");
        detail.className = "lamp-differences";
        detail.append(control("h3", "逐处核对结果"));
        this.showComparisons(current, detail, true);
        targets.after(detail);
        const heading = detail.querySelector("h3");
        if (heading) {
          heading.tabIndex = -1;
          heading.focus({ preventScroll: true });
        }
        detail.scrollIntoView({ block: "start" });
        this.status(this.sync!.status + " · 无法证明新建时保持待审。");
      }),
    );
    this.status(
      missing
        ? "当前文档待核实。可重新选稿，或点「完整核对已发布来源」核查原任务。"
        : "已核对 · " + state.Name + " · " + when(state.Now),
    );
  }
  private async scan(targets: Row[], settings: Row, only?: string) {
    await this.sync?.run();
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
        "每次最多 2,000 篇。列表按来源索引排列，可能与思源自定义顺序不同。可调整同级序号，数字较小的在前，站点指定顺序优先。未选父页不会进入目录。普通备注可能随正文发布，编辑前请暂停并确认。",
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
          flags.set(
            k,
            await this.sync!.verify(
              s,
              row,
              attr,
              mark(attr) === "clear" ? await this.source.raw(k) : undefined,
            ),
          );
        }
        if ([...d.ancestors, d.id].some((k) => flags.get(k) === false)) {
          panel.append(
            control("p", d.title + " · 草稿、排除或私密限制，已跳过。"),
          );
          continue;
        }
        const pick = checkbox(
          d.title + " · " + d.id,
          only ? only === d.id : true,
        );
        const line = control("div");
        line.className = "lamp-source-line";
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
    if (r.Available && r.URL)
      box.append(
        control(
          "p",
          r.URL +
            " · " +
            (r.Deadline ? "截止 " + when(r.Deadline) : "无时间截止"),
        ),
        this.button("复制链接", async () => {
          await navigator.clipboard.writeText(r.URL);
          this.status("已复制链接，不含密码。");
        }),
      );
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
    const todo = this.panel("原操作与待处理");
    for (const o of s.Operations.filter(
      (op: Row) => op.State === "requested",
    )) {
      todo.append(
        control("p", "作者请求重新核对 · " + o.Sources.join("、")),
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
          control("small", label(dest) + " · " + item.source.id),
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
        item.append(
          control(
            "strong",
            ID.slice(0, 8) +
              " · " +
              (s.Dest.find((a: Row) => a.ID === r.Target)?.Name || "本次操作"),
          ),
        );
        this.result(item, r);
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
            sc.Root +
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
    this.status(this.sync!.status + " · 无法证明新建时保持待审。");
  }
}
