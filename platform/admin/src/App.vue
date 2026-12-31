<script setup lang="ts">
import { ref, computed, watch, nextTick } from "vue";
import Login from "./Login.vue";
import Site from "./Site.vue";
import Devices from "./Devices.vue";
import History from "./History.vue";
import Maintenance from "./Maintenance.vue";
import {
  actions,
  act,
  busy,
  data,
  current,
  error,
  notice,
  loading,
  recovery,
  page,
  target,
  go,
  refresh,
  stamp,
  sites,
  shares,
  filter,
  states,
  kinds,
  copy,
  ask,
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
const icons = ["◫", "↗", "◈", "≡", "⇄", "◇", "⚙"];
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
  (page.value === "站点" ? sites : shares).value.filter(
    (d) =>
      (!status.value || d.Status === status.value) &&
      [
        d.Name,
        d.Note,
        d.URL,
        ...d.Pages.flatMap((p: Row) => [p.Title, p.Source]),
      ]
        .join(" ")
        .includes(filter.value),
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
watch(page, () => (status.value = ""));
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
  await post({ Action: "logout" }).catch(() => {});
  data.value = undefined;
  recovery.value = "";
  preview.value = undefined;
  go("概览");
}
refresh();
</script>
<template>
  <div class="flash" v-if="notice || error || pending || reports.length">
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-for="s in reports" :key="s">{{ s }}</p>
    <button v-if="pending" @click="checkPending">继续核实原操作</button
    ><button
      @click="
        error = notice = '';
        reports = [];
      "
      aria-label="关闭消息"
    >
      关闭
    </button>
  </div>
  <p class="empty" v-if="loading">正在核验会话…</p>
  <Login v-else-if="!data" />
  <div class="app" v-else>
    <aside>
      <div class="logo"><i>灯</i>灯台</div>
      <nav>
        <button
          v-for="(s, i) in nav"
          :key="s"
          :aria-current="page === s ? 'page' : undefined"
          @click="go(s)"
        >
          <span aria-hidden="true">{{ icons[i] }}</span>{{ s }}
        </button>
      </nav>
      <button class="logout" @click="logout">退出登录</button>
    </aside>
    <main class="workspace" :inert="busy">
      <header class="bar">
        <div>
          <small>{{ data.Name }}　/　发布管理</small>
          <h1>{{ current?.Name || page }}</h1>
        </div>
        <div class="actions">
          <button @click="refresh" :disabled="busy">刷新状态</button
          ><button
            v-if="['站点', '概览'].includes(page) && !target"
            class="primary"
            @click="go('新建站点')"
          >
            ＋ 新建站点
          </button>
        </div>
      </header>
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
        <div class="metrics">
          <button
            v-for="[key, count, label] in [
              ['站点', sites.length, '全部站点'],
              ['独立分享', live.length, '有效分享'],
              ['同步与设备', active.length, '已授权设备'],
            ]"
            :key="key"
            @click="go(String(key))"
          >
            <span>{{ label }} ↗</span><strong>{{ count }}</strong>
          </button>
        </div>
        <section class="panel hero" v-if="!active.length">
          <p class="eyebrow">从一篇文章开始</p>
          <h2>把思源里的文档分享给读者</h2>
          <p>
            无需建站。先连接桌面插件，再从思源选稿、核对附件和读者预览。固定快照会保留确认时的内容。
          </p>
          <button class="primary" @click="go('同步与设备')">连接思源 →</button>
        </section>
        <section class="panel">
          <div class="bar">
            <h2>待处理</h2>
            <small>核对于 {{ stamp(data.Now) }} · {{ data.Zone }}</small>
          </div>
          <button class="line" @click="go('同步与设备')">
            等待批准的配对
            <b
              >{{
                data.Devices.filter(
                  (d: Row) => d.Status === "pending" && d.Until > data!.Now,
                ).length
              }}
              →</b
            >
          </button>
          <button class="line" @click="go('发布记录')">
            候选与未完成的操作 <b>{{ data.Operations.length }} →</b>
          </button>
          <button class="line" @click="go('独立分享')">
            三天内到期的分享 <b>{{ due.length }} →</b>
          </button>
          <button class="line" @click="go('发布记录')">
            设备核对提示
            <b
              >{{
                data.Devices.reduce(
                  (count: number, d: Row) =>
                    count + (d.LastCheck?.Issues?.length || 0),
                  0,
                )
              }}
              →</b
            ></button
          ><button class="line" @click="go('维护')">
            <template v-if="data.Maintenance.Mode === 'disabled'"
              >存储策略 <b>备份已停用 →</b></template
            >
            <template v-else
              >最近有效备份
              <b>{{ stamp(data.Maintenance.Valid) }} →</b></template
            >
          </button>
        </section>
        <section class="panel">
          <h2>最近活动</h2>
          <p
            v-for="(e, i) in [...(data.Events || [])].reverse().slice(0, 6)"
            :key="i"
          >
            {{ stamp(e.At) }}　{{ actions[e.Action] || e.Action }} ·
            {{ states[e.Result] || e.Result }}
          </p>
        </section>
      </template>
      <Site :key="target" v-else-if="target || page === '新建站点'" />
      <template v-else-if="['站点', '独立分享'].includes(page)">
        <div class="bar search">
          <input
            placeholder="按标题、备注、入口、来源查找"
            aria-label="筛选目的地"
            v-model.trim="filter"
          /><select aria-label="按状态筛选" v-model="status">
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
        </div>
        <section v-if="!list.length" class="panel empty">
          <h2>
            {{
              filter || status
                ? "没有匹配的记录"
                : page === "站点"
                  ? "尚未建站"
                  : "还没有独立分享"
            }}
          </h2>
          <p>
            {{
              filter || status
                ? "请调整筛选条件。"
                : page === "站点"
                  ? "创建博客、知识库或产品手册，每个站点都可独立管理。"
                  : "从思源插件选择文档，再新建分享。无需创建站点。"
            }}
          </p>
          <button
            v-if="!status && !filter"
            @click="go(page === '站点' ? '新建站点' : '同步与设备')"
          >
            {{ page === "站点" ? "创建首个站点" : "连接思源" }}</button><button
            v-else
            @click="filter = status = ''"
          >
            清除筛选
          </button>
        </section>
        <div class="cards">
          <button
            v-for="d in list"
            :key="d.ID"
            class="panel card"
            @click="go(page, d.ID)"
          >
            <div class="bar">
              <strong>{{ kinds[d.Kind] }} · {{ d.Pages.length }} 篇</strong
              ><span class="badge" :class="{ on: d.Status === 'live' }">{{
                states[d.Status]
              }}</span>
            </div>
            <h2>
              {{
                d.Kind === "share"
                  ? d.Note || d.Pages[0]?.Title || d.Name
                  : d.Name
              }}
            </h2>
            <p>
              {{
                d.Kind === "share"
                  ? (d.Protected ? "密码" : "持址可读") +
                    " · " +
                    (d.Follow ? "跟随" : "固定") +
                    " · " +
                    (d.Deadline ? stamp(d.Deadline) : "永久")
                  : d.URL
              }}
            </p>
            <small>管理 {{ d.ID.slice(0, 8) }} ↗</small>
          </button>
        </div>
      </template>
      <Devices v-else-if="page === '同步与设备'" /><History
        v-else-if="page === '发布记录'"
      /><Maintenance v-else-if="page === '维护'" />
      <template v-else-if="page === '平台设置'"
        ><form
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
          <label
            >新登录口令<input
              v-model="pass"
              type="password"
              required
              minlength="12"
              autocomplete="new-password" /></label
          ><button>更换登录与恢复证明</button>
        </form>
        <p>
          灯台 0.5.3 ·
          <a href="/admin/NOTICE-ui.txt" target="_blank" rel="noopener"
            >组件许可</a
          >
          · 自有部分 © 2026 aaqinghui，采用 MIT
          许可。外部下载、订阅与截图无法召回。
        </p></template
      >
    </main>
  </div>
  <dialog ref="dialog" @cancel.prevent="finish(false)">
    <form @submit.prevent="finish(true)">
      <h2>核对操作</h2>
      <p class="pre">{{ question }}</p>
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
  <dialog ref="modal" class="proof" @cancel.prevent="preview = undefined">
    <template v-if="preview"
      ><div class="bar">
        <h2>读者预览 · {{ preview.Title || name(preview.Target) }}</h2>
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
      <div v-for="p in preview.Pages || [preview]" :key="p.Source">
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
