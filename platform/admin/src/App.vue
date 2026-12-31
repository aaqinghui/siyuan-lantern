<script setup lang="ts">
import { ref, computed, watch, nextTick, onUnmounted } from "vue";
import Glyph from "./Glyph.vue";
import Login from "./Login.vue";
import Site from "./Site.vue";
import Devices from "./Devices.vue";
import History from "./History.vue";
import Maintenance from "./Maintenance.vue";
import {
  actions,
  shareTitle as title,
  shareAccess,
  linkTail,
  act,
  busy,
  data,
  current,
  error,
  notice,
  loading,
  offline,
  copyMessage,
  copyFailed,
  clearCopy,
  clearSession,
  recovery,
  page,
  target,
  go,
  refresh,
  stamp,
  sites,
  shares,
  states,
  kinds,
  copy,
  question,
  dialog,
  finish,
  answer,
  reauth,
  preview,
  frame,
  pending,
  checkPending,
  reports,
  name,
  type Row,
  post,
} from "./service";
const nav = [
  "概览",
  "独立分享",
  "站点",
  "发布记录",
  "同步与设备",
  "维护",
  "平台设置",
];
const folded = ref(true);
const keyword = ref("");
const shown = ref("");
const heading = ref<HTMLElement>();
const menuButton = ref<HTMLButtonElement>();
function closeMenu() {
  if (folded.value || !menuButton.value?.getClientRects().length) return;
  folded.value = true;
  menuButton.value.focus();
}
const listPage = computed(() =>
  page.value === "新建站点" ? "站点" : page.value,
);
const minute = (time: number) => stamp(time).replace(/:\d\d$/, "");
const sameTitles = computed(() => {
  const counts = new Map<string, number>();
  for (const d of listSource.value)
    counts.set(title(d), (counts.get(title(d)) || 0) + 1);
  return counts;
});
function distinguish(d: Row) {
  if ((sameTitles.value.get(title(d)) || 0) < 2 || d.Kind !== "share")
    return "";
  const p = d.Pages[0];
  return [
    d.Pages[1]?.Title ? "另含《" + d.Pages[1].Title + "》" : "",
    linkTail(d) || (p?.Updated ? "更新于 " + minute(p.Updated) : ""),
  ]
    .filter(Boolean)
    .join(" · ");
}
const listSource = computed(() =>
  page.value === "站点" ? sites.value : shares.value,
);
let listPosition = 0;
let lastRow = "";
function openRow(id: string) {
  lastRow = id;
  listPosition = window.scrollY;
  go(page.value, id);
}
async function back() {
  go(listPage.value);
  await nextTick();
  const row = document.getElementById("entry-" + lastRow);
  if (row) {
    row.focus({ preventScroll: true });
    window.scrollTo(0, listPosition);
  }
}
function clearFilters() {
  keyword.value = status.value = shown.value = "";
}
function navigate(s: string) {
  folded.value = true;
  if (s === listPage.value && (target.value || page.value === "新建站点")) {
    void back();
    return;
  }
  go(s);
  heading.value?.focus({ preventScroll: true });
}

const config = ref<Row>({}),
  pass = ref(""),
  modal = ref<HTMLDialogElement>(),
  status = ref("");
const live = computed(() => shares.value.filter((d) => d.Status === "live"));
const active = computed<Row[]>(
  () =>
    data.value?.Devices.filter(
      (d: Row) => d.Status === "active" && data.value!.Now < d.Until,
    ) || [],
);
const list = computed(() =>
  listSource.value.filter(
    (d) =>
      (!status.value || d.Status === status.value) &&
      [
        d.Name,
        d.Note,
        d.URL,
        ...d.Pages.flatMap((p: Row) => [p.Title, p.Source]),
      ]
        .join(" ")
        .toLowerCase()
        .includes(keyword.value.toLowerCase()),
  ),
);
const due = computed(() =>
  live.value.filter(
    (d) => d.Deadline && d.Deadline - data.value!.Now < 3 * 86400000,
  ),
);
watch(data, (s) => {
  if (s) config.value = { ...s.Settings };
});
let timer: number | undefined;
watch(notice, (text) => {
  clearTimeout(timer);
  if (text) timer = window.setTimeout(() => (notice.value = ""), 3600);
});
onUnmounted(() => clearTimeout(timer));
watch(listPage, () => {
  clearFilters();
  lastRow = "";
});
watch([page, target], async () => {
  folded.value = true;
  await nextTick();
  if (!document.activeElement?.classList.contains("card"))
    heading.value?.focus({ preventScroll: true });
});
const requests = computed<Row[]>(
  () =>
    data.value?.Devices.filter(
      (d: Row) => d.Status === "pending" && d.Until > data.value!.Now,
    ) || [],
);
const pairing = computed(() => requests.value.length);
const reviews = computed(
  () =>
    data.value?.Operations.filter((o: Row) => o.State === "review" && !o.Auto)
      .length || 0,
);
const issues = computed(
  () =>
    data.value?.Devices.reduce(
      (total: number, d: Row) => total + (d.LastCheck?.Issues?.length || 0),
      0,
    ) || 0,
);
const firstUse = computed(
  () => !data.value?.Dest.length && !active.value.length && !pairing.value,
);
const recent = computed(() =>
  (data.value?.Dest || [])
    .map((d: Row) => ({
      d,
      updated: d.Pages.reduce(
        (at: number, p: Row) => Math.max(at, p.Updated || 0),
        0,
      ),
    }))
    .filter((r: Row) => r.updated)
    .sort((a: Row, b: Row) => b.updated - a.updated)
    .slice(0, 5),
);
watch(data, (value) => {
  if (!value) {
    clearFilters();
    lastRow = "";
    pass.value = "";
    config.value = {};
    folded.value = true;
  }
});

watch(preview, async (v) => {
  await nextTick();
  if (v) modal.value?.showModal();
  else modal.value?.close();
});
function approve() {
  const r = preview.value!;
  preview.value = undefined;
  act(
    { Action: "commit", Actor: r.Actor, ID: r.ID, Confirm: r.Confirm },
    "确认本处的完整读者预览与访问条件？对已全撤的来源，本次只批准新的指定副本。",
  );
}
async function logout() {
  try {
    await post({ Action: "logout" });
  } catch (e: any) {
    if (e.status !== 401) {
      error.value = "退出未确认。请检查网络，再点退出登录。";
      return;
    }
  }
  clearSession();
  go("概览");
}
refresh();
</script>
<template>
  <div
    class="flash"
    v-if="notice || error || pending || reports.length || copyMessage"
  >
    <p v-if="copyMessage" :role="copyFailed ? 'alert' : 'status'">
      {{ copyMessage }}
    </p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-for="s in reports" :key="s">{{ s }}</p>
    <button v-if="pending" @click="checkPending">继续核实原操作</button
    ><button
      @click="
        error = notice = '';
        clearCopy();
        reports = [];
      "
      aria-label="关闭消息"
    >
      关闭
    </button>
  </div>
  <p class="empty" v-if="loading">正在核验会话…</p>
  <main v-else-if="!data && offline" class="login">
    <section>
      <h1>暂时连不上灯台</h1>
      <p>还没核实登录状态。恢复网络后重试，无需重新输入口令。</p>
      <button class="primary" @click="refresh">重试连接</button>
    </section>
  </main>
  <main v-else-if="!data && recovery" class="login">
    <section>
      <h1>单独保存恢复证明</h1>
      <p>登录口令已更换。保存新证明后重新登录。</p>
      <code>{{ recovery }}</code><button @click="copy(recovery)">
        复制恢复证明</button
      ><button @click="recovery = ''">已安全保存</button>
    </section>
  </main>
  <Login v-else-if="!data" />
  <div class="app" v-else :class="{ folded }">
    <aside @keydown.esc="closeMenu">
      <div class="brand">
        <div class="logo"><i>灯</i>灯台</div>
        <span class="platform-name" :title="data.Name">{{ data.Name }}</span>
        <button
          ref="menuButton"
          class="fold icon"
          aria-controls="navigation"
          :aria-expanded="!folded"
          :aria-label="folded ? '展开导航' : '收起导航'"
          @click="folded = !folded"
        >
          <Glyph :name="folded ? 'menu' : 'close'" />
        </button>
      </div>
      <nav id="navigation" aria-label="发布管理">
        <button
          v-for="s in nav"
          :key="s"
          :aria-current="listPage === s ? 'page' : undefined"
          @click="navigate(s)"
        >
          <Glyph :name="s" />{{ s }}
        </button>
        <button class="logout" @click="logout">
          <Glyph name="exit" />退出登录
        </button>
      </nav>
    </aside>
    <main class="workspace" :inert="busy">
      <header>
        <button
          v-if="target || page === '新建站点'"
          class="link back"
          @click="back"
        >
          <Glyph name="back" />返回列表
        </button>
        <div class="heading">
          <h1 ref="heading" tabindex="-1">
            {{ current ? title(current) : page }}
          </h1>
          <button
            class="refresh link"
            @click="refresh"
            :disabled="busy"
            aria-label="刷新状态"
            title="刷新状态"
          >
            <Glyph name="refresh" /><span>刷新状态</span>
          </button>
          <button
            v-if="
              ['站点', '概览'].includes(page) &&
              !target &&
              (page === '站点' || (!firstUse && !pairing))
            "
            class="primary"
            aria-label="＋ 新建站点"
            @click="go('新建站点')"
          >
            <Glyph name="plus" />新建站点
          </button>
        </div>
      </header>
      <p v-if="offline" class="panel warning">
        上次刷新失败，以下内容可能已过时。请先刷新状态。
      </p>
      <p v-if="busy">正在处理，请等待核实…</p>
      <p
        v-if="data?.Maintenance?.Mode === 'disabled'"
        class="panel warning"
        role="status"
      >
        无备份模式。磁盘损坏无法恢复数据。管理身份恢复证明只能找回登录权限。
      </p>
      <section class="panel warning" v-if="recovery">
        <h2>单独保存恢复证明</h2>
        <p>请保存在创作设备以外的安全位置。离开后无法再次查看。</p>
        <code>{{ recovery }}</code>
        <div class="actions">
          <button @click="copy(recovery)">复制恢复证明</button
          ><button @click="recovery = ''">已安全保存</button>
        </div>
      </section>
      <template v-if="page === '概览'">
        <section class="start panel" v-if="firstUse">
          <Glyph name="同步与设备" />
          <h2>从思源分享第一篇文档</h2>
          <p>在思源桌面端打开「灯台」，填入管理地址并申请配对。</p>
          <div class="address">
            <code>{{ data.Settings.Base }}</code><button
              @click="copy(data.Settings.Base)"
            >
              <Glyph name="copy" />复制地址
            </button>
          </div>
          <p>
            在这里批准配对并授权，再回思源预览并分享。只分享一篇时，选择「仅授权本文」。
          </p>
          <button class="primary" @click="go('同步与设备')">
            连接思源<Glyph name="next" />
          </button>
        </section>
        <section class="panel tasks">
          <div class="bar">
            <h2>待处理</h2>
            <small>已核对 · {{ minute(data.Now) }}</small>
          </div>
          <div v-for="device in requests" :key="device.ID" class="request bar">
            <div>
              <strong>{{ device.Name }}</strong>
              <p>
                {{ device.Requested ? "申请配对并仅分享本文" : "申请连接思源" }}
                · {{ minute(device.Created) }}
              </p>
            </div>
            <button class="primary" @click="go('同步与设备')">
              查看请求<Glyph name="next" />
            </button>
          </div>
          <button class="line" v-if="reviews" @click="go('发布记录')">
            <Glyph name="page" />等待你审阅的稿件<b>{{ reviews }} 组</b
            ><Glyph name="next" />
          </button>
          <button
            class="line"
            v-if="data.Operations.length > reviews"
            @click="go('发布记录')"
          >
            <Glyph name="发布记录" />尚未完成的发布与核对<b
              >{{ data.Operations.length - reviews }} 项</b
            ><Glyph name="next" />
          </button>
          <button class="line" v-if="issues" @click="go('发布记录')">
            <Glyph name="发布记录" />需要核对的来源变化<b>{{ issues }} 项</b
            ><Glyph name="next" />
          </button>
          <button
            class="line"
            v-for="d in due"
            :key="d.ID"
            @click="go('独立分享', d.ID)"
          >
            <Glyph name="独立分享" /><span>{{ title(d) }}</span
            ><b>{{ minute(d.Deadline) }} 到期</b><Glyph name="next" />
          </button>
          <p
            v-if="!pairing && !issues && !data.Operations.length && !due.length"
            class="caught-up"
          >
            <Glyph name="check" />暂时没有待处理的事项。
          </p>
        </section>
        <section
          v-if="!firstUse && !active.length && !pairing"
          class="panel bar"
        >
          <h2>没有可用的授权设备</h2>
          <button @click="go('同步与设备')">连接思源</button>
        </section>
        <section v-if="active.length && !data.Dest.length" class="panel start">
          <h2>回到思源选稿</h2>
          <p>
            在思源桌面插件中选择已授权的文档，核对预览后提交。如果还没有权限，请先配置设备授权。
          </p>
          <button @click="go('同步与设备')">管理设备授权</button>
        </section>
        <div class="summary" v-if="!firstUse">
          <button v-if="sites.length" @click="go('站点')">
            全部站点 <b>{{ sites.length }}</b>
          </button>
          <button v-if="live.length" @click="go('独立分享')">
            有效分享 <b>{{ live.length }}</b>
          </button>
          <button v-if="active.length" @click="go('同步与设备')">
            已授权设备 <b>{{ active.length }}</b>
          </button>
        </div>
        <section class="panel" v-if="recent.length">
          <h2>最近更新</h2>
          <button
            class="line"
            v-for="{ d, updated } in recent"
            :key="d.ID"
            @click="go(d.Kind === 'share' ? '独立分享' : '站点', d.ID)"
          >
            <Glyph :name="d.Kind === 'share' ? '独立分享' : '站点'" /><span>{{
              title(d)
            }}</span
            ><small>{{ minute(updated) }}</small
            ><Glyph name="next" />
          </button>
        </section>
        <section class="panel" v-if="data.Events?.length">
          <div class="bar">
            <h2>最近活动</h2>
            <button class="link" @click="go('发布记录')">
              查看记录<Glyph name="next" />
            </button>
          </div>
          <div
            v-for="(e, i) in [...data.Events].reverse().slice(0, 6)"
            :key="i"
            class="event"
          >
            <strong>{{ actions[e.Action] || e.Action }}</strong><span>{{
              states[e.Result] || e.Result
            }}</span
            ><small>{{ minute(e.At) }}</small>
          </div>
        </section>
        <button class="link" @click="go('维护')">
          {{
            data.Maintenance.Mode === "disabled"
              ? "备份已停用"
              : data.Maintenance.Valid
                ? "最近有效备份 · " + stamp(data.Maintenance.Valid)
                : "查看存储与备份"
          }}<Glyph name="next" />
        </button>
      </template>
      <Site :key="target" v-else-if="target || page === '新建站点'" />
      <template v-else-if="['站点', '独立分享'].includes(page)">
        <div v-if="listSource.length || keyword || status" class="search">
          <div class="finder">
            <Glyph name="search" /><input
              type="search"
              placeholder="标题、备注、入口或来源"
              aria-label="筛选目的地"
              v-model.trim="keyword"
            />
          </div>
          <select aria-label="按状态筛选" v-model="status">
            <option value="">全部状态</option>
            <option
              v-for="s in page === '站点'
                ? ['draft', 'live', 'stopped', 'bin', 'cleaning']
                : ['live', 'revoked', 'expired', 'held']"
              :key="s"
              :value="s"
            >
              {{ states[s] }}
            </option>
          </select>
          <small aria-live="polite">{{ list.length }} 项</small
          ><button
            v-if="(keyword || status) && list.length"
            class="link"
            @click="clearFilters"
          >
            清除筛选
          </button>
        </div>
        <section v-if="!list.length" class="panel empty">
          <Glyph :name="keyword || status ? 'search' : page" />
          <h2>
            {{
              keyword || status
                ? "没有匹配的记录"
                : page === "站点"
                  ? "尚未建站"
                  : "还没有独立分享"
            }}
          </h2>
          <p>
            {{
              keyword || status
                ? "请调整标题或状态筛选。"
                : page === "站点"
                  ? "博客、知识库和产品手册都从草稿开始，启用后读者才能访问。"
                  : "从思源桌面端打开「灯台」，选择文档并预览，再新建分享。首次使用请先连接思源。"
            }}
          </p>
          <button v-if="keyword || status" @click="clearFilters">
            清除筛选
          </button>
          <button v-else-if="page === '站点'" @click="go('新建站点')">
            创建首个站点
          </button>
          <button v-else @click="go('同步与设备')">
            {{ active.length ? "管理设备授权" : "连接思源" }}
          </button>
        </section>
        <section class="directory" v-else :aria-label="page + '列表'">
          <div class="columns">
            <span>{{ page === "站点" ? "站点名称" : "分享标题" }}</span><span
              >发布状态</span
            ><span>{{ page === "站点" ? "读者入口" : "访问条件" }}</span>
          </div>
          <article v-for="d in list" :key="d.ID" class="entry">
            <button class="card" :id="'entry-' + d.ID" @click="openRow(d.ID)">
              <span class="identity"
                ><strong :id="'title-' + d.ID">{{ title(d) }}</strong>
                <small
                  >{{
                    d.Kind === "share"
                      ? d.Follow
                        ? "跟随来源"
                        : "固定快照"
                      : kinds[d.Kind]
                  }}
                  · {{ d.Pages.length }} 篇</small
                >
                <small v-if="d.Note && d.Note !== title(d)">{{
                  d.Note
                }}</small><small v-if="distinguish(d)">{{
                  distinguish(d)
                }}</small>
              </span>
              <span class="badge" :class="{ on: d.Status === 'live' }">{{
                states[d.Status]
              }}</span>
              <span class="condition" v-if="d.Kind === 'share'"
                ><span
                  ><Glyph
                    v-if="d.Status === 'live' && d.URL"
                    :name="d.Protected ? 'lock' : '独立分享'"
                  />{{ shareAccess(d) }}</span
                ><small v-if="d.Status === 'live' && d.URL">{{
                  d.Deadline ? minute(d.Deadline) + " 到期" : "永久有效"
                }}</small></span
              >
              <span class="condition" v-else
                >{{
                  d.Status !== "live"
                    ? "未开放"
                    : d.Policy.Discover === "on"
                      ? "站内可发现"
                      : "仅直达"
                }}<small>{{ d.URL }}</small></span
              >
            </button>
            <div class="tools">
              <button
                class="link"
                v-if="d.Status === 'live' && d.URL"
                :aria-describedby="'title-' + d.ID"
                :aria-expanded="shown === d.ID"
                @click="shown = shown === d.ID ? '' : d.ID"
              >
                {{ shown === d.ID ? "收起链接" : "查看并复制" }}
              </button>
              <button
                class="link"
                :aria-describedby="'title-' + d.ID"
                @click="openRow(d.ID)"
              >
                管理<Glyph name="next" />
              </button>
            </div>
            <div
              class="address"
              v-if="d.Status === 'live' && d.URL && shown === d.ID"
            >
              <a :href="d.URL" target="_blank" rel="noreferrer"
                >{{ d.URL }} <Glyph name="external"
              /></a>
              <button @click="copy(d.URL)">
                <Glyph name="copy" />复制链接
              </button>
            </div>
          </article>
        </section>
      </template>
      <Devices v-else-if="page === '同步与设备'" /><History
        v-else-if="page === '发布记录'"
      /><Maintenance v-else-if="page === '维护'" />
      <template v-else-if="page === '平台设置'"
        ><div class="settings">
          <form
            class="panel"
            @submit.prevent="
              act(
                { Action: 'settings', Settings: config },
                '确认保存？默认期限与回收期只影响后续新建和删除。',
              )
            "
          >
            <h2>平台与默认值</h2>
            <p>
              管理及分享入口 {{ config.Base
              }}<br />访问地址由部署者设置。以此地址的根路径建站可指定平台首页。回环地址仅供本机使用。
            </p>
            <div class="fields">
              <label
                >平台显示名<input required v-model.trim="config.Name" /></label
              ><label>时区<input v-model.trim="config.Zone" required /></label
              ><label
                >新分享有效天数<input
                  type="number"
                  min="1"
                  max="3650"
                  v-model.number="config.Days"
                  required /></label
              ><label
                >站点回收天数<input
                  type="number"
                  min="1"
                  max="3650"
                  v-model.number="config.Retention"
                  required /></label
              ><label v-if="data?.Maintenance?.Mode !== 'disabled'"
                >保留备份份数<input
                  type="number"
                  min="1"
                  max="90"
                  v-model.number="config.Keep"
                  required
              /></label>
            </div>
            <label v-if="data?.Maintenance?.Mode !== 'disabled'" class="check"
              ><input
                type="checkbox"
                v-model="config.AutoBackup"
              />每天自动备份</label
            ><label class="check"
              ><input
                type="checkbox"
                v-model="config.PasswordDefault"
              />新分享默认要求密码</label
            ><button class="primary">保存默认值</button>
          </form>
          <form
            class="panel"
            @submit.prevent="
              act(
                { Action: 'reset', Password: pass },
                '将退出全部管理会话并替换恢复证明。确认继续？',
                true,
                () => (pass = ''),
              )
            "
          >
            <h2>作者安全</h2>
            <p>更换口令将退出所有管理会话并替换恢复证明。</p>
            <label
              >新登录口令<input
                v-model="pass"
                type="password"
                required
                minlength="12"
                autocomplete="new-password" /></label
            ><button>更换登录与恢复证明</button>
          </form>
        </div>
        <p class="license">
          灯台 0.6.0 ·
          <a href="/admin/NOTICE-ui.txt" target="_blank" rel="noopener"
            >组件许可</a
          >
          · 自有部分 © 2026 aaqinghui，采用 MIT
          许可。外部下载、订阅与截图无法召回。
        </p></template
      >
    </main>
  </div>
  <dialog
    aria-labelledby="confirm-heading"
    ref="dialog"
    @cancel.prevent="finish(false)"
  >
    <form @submit.prevent="finish(true)">
      <h2 id="confirm-heading">核对操作</h2>
      <p class="pre">{{ question }}</p>
      <p v-if="reauth">这项操作会改变权限或影响数据，需要单独验证。</p>
      <label v-if="reauth"
        >再次输入登录口令<input
          type="password"
          required
          v-model="answer"
          autocomplete="current-password"
      /></label>
      <div class="actions">
        <button autofocus type="button" @click="finish(false)">取消</button
        ><button class="primary">确认执行</button>
      </div>
    </form>
  </dialog>
  <dialog
    aria-labelledby="preview-heading"
    ref="modal"
    class="proof"
    @cancel.prevent="preview = undefined"
  >
    <template v-if="preview"
      ><div class="bar">
        <h2 id="preview-heading">
          读者预览 · {{ preview.Title || name(preview.Target) }}
        </h2>
        <button autofocus @click="preview = undefined">关闭预览</button>
      </div>
      <p v-if="preview.Pages">
        {{ preview.Protected ? "密码访问" : "按当前访问设置" }} ·
        {{
          preview.Deadline
            ? stamp(preview.Deadline)
            : preview.Duration
              ? "生效后 " + preview.Duration / 3600000 + " 小时"
              : "无时间截止"
        }}
        · 移除 {{ preview.Remove?.join("、") || "无" }}
      </p>
      <p class="preview-state">
        {{
          preview.State === "review"
            ? "待批准的候选内容，尚未生效"
            : "当前保存的版本，实际访问以入口状态和权限为准"
        }}
      </p>
      <div
        class="preview-page"
        v-for="p in preview.Pages || [preview]"
        :key="p.Source"
      >
        <h3>
          {{ p.Title }} {{ p.Version ? "v" + p.Version : "" }}
          {{ p.Change || "" }}
        </h3>
        <p>{{ p.Summary }} {{ (p.Assets || p.Files)?.join("、") }}</p>
        <details v-if="p.Before">
          <summary>对照线上版与原附件</summary>
          <p>{{ p.PreviousFiles?.join("、") }}</p>
          <iframe
            title="线上内容"
            sandbox=""
            :srcdoc="frame(p.Before)"
          ></iframe>
        </details>
        <iframe sandbox="" title="安全预览" :srcdoc="frame(p.Preview)"></iframe>
      </div>
      <button
        class="primary"
        v-if="preview.State === 'review'"
        @click="approve"
      >
        批准本次候选
      </button></template
    >
  </dialog>
</template>
