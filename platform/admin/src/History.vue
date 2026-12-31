<script setup lang="ts">
import { computed, ref, nextTick } from "vue";
import {
  actions,
  data,
  act,
  go,
  name,
  short,
  filter,
  states,
  type Row,
  stamp,
  preview,
  copy,
} from "./service";
const actor = ref(""),
  station = ref(""),
  outcome = ref(""),
  since = ref("");
const sourceInput = ref<HTMLInputElement>();
const activity = ref<HTMLHeadingElement>();
async function inspect(source: string) {
  filter.value = source;
  await nextTick();
  sourceInput.value?.focus();
  sourceInput.value?.scrollIntoView({ block: "center" });
}
function resetFilters() {
  actor.value = station.value = outcome.value = since.value = filter.value = "";
}
function sourceTitle(src: string, rows: Row[]) {
  return rows.find((r) => r.p?.Source === src)?.p.Title;
}
const bySource = computed(() => {
  const m = new Map<string, Row[]>();
  function add(src: string, row: Row) {
    if (!m.has(src)) m.set(src, []);
    m.get(src)!.push(row);
  }
  for (const d of data.value!.Dest)
    for (const p of d.Pages) {
      add(p.Source, {
        d,
        p,
        desc:
          d.Kind === "share"
            ? d.Pages.length === 1
              ? "整链撤销"
              : "仅移除此篇，保留原链"
            : "关闭本站文章",
      });
      for (const r of p.Refs || [])
        add(r.Source, {
          d,
          p,
          desc: r.Required ? "关联页待复核" : "剥离关联引用",
        });
    }
  for (const o of data.value!.Operations)
    for (const src of o.Sources || []) add(src, { op: o, desc: "阻止旧任务" });
  return m;
});
const groups = computed(() => {
  return [...bySource.value.entries()].filter(
    ([src, rows]) =>
      !filter.value ||
      src.includes(filter.value) ||
      rows.some((r) => r.p?.Title.includes(filter.value)),
  );
});
const events = computed<Row[]>(() =>
  [...(data.value!.Events || [])]
    .reverse()
    .filter(
      (e) =>
        (!filter.value || e.Source.includes(filter.value)) &&
        (!actor.value || actor.value === e.Actor) &&
        (!station.value || station.value === e.Target) &&
        (!outcome.value || outcome.value === e.Result) &&
        (!since.value || e.At >= Date.parse(since.value)),
    ),
);
// Preserve correlations within this report without including raw workspace,
// device or publication identifiers, names, links or source fragments.
const diagnostic = computed(() => {
  const labels = new Map<string, string>();
  const counters = new Map<string, number>();
  const label = (type: string, id: string) => {
    if (!id) return "";
    const k = type + "/" + id;
    if (!labels.has(k)) {
      const seq = (counters.get(type) || 0) + 1;
      counters.set(type, seq);
      labels.set(k, type + " " + seq);
    }
    return labels.get(k)!;
  };
  const rows = events.value.map((e) => ({
    At: stamp(e.At),
    Actor:
      e.Actor === "author"
        ? "作者"
        : e.Actor === "system"
          ? "平台"
          : label("设备", e.Actor),
    Target: label("去向", e.Target),
    Source: label("稿件", e.Source),
    Action: Object.hasOwn(actions, e.Action) ? actions[e.Action] : "其他操作",
    Result: Object.hasOwn(states, e.Result) ? states[e.Result] : "已记录",
    Version: Number.isSafeInteger(e.Version) ? e.Version : 0,
  }));
  return data.value?.Maintenance?.Mode === "disabled"
    ? { BackupMode: "disabled", Warning: "磁盘损坏无法恢复数据", Events: rows }
    : rows;
});
function downloadReport() {
  const link = document.createElement("a");
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(diagnostic.value, null, 2)], {
      type: "application/json",
    }),
  );
  link.download = "lantern-diagnostic.json";
  link.href = url;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
const problems = computed(() =>
  data.value!.Devices.flatMap((device: Row) =>
    (device.LastCheck?.Issues || []).map((issue: Row) => ({
      ...issue,
      device,
    })),
  ),
);
const reasons: Record<string, string> = {
  missing: "来源待核实",
  restricted: "限制或覆盖变化",
  changed: "稿件待审",
  unstable: "尚未稳定",
  conflict: "基准变化",
  asset: "附件新增或替换",
  empty: "正文已清空，待人工核对",
  complex: "引用或动态区变化",
};
function withdraw(src: string, rows: Row[], syncOnly = false) {
  act(
    {
      Action: "withdraw",
      Source: src,
      Terminate: true,
      Mode: syncOnly ? "syncOnly" : "",
    },
    "撤回来源 " +
      src +
      (syncOnly
        ? " 的所有同步副本？固定快照保持原访问条件，未完成的旧稿会被阻止。\n"
        : " 的全部去向？包括固定快照、跟随分享和刚生效的新副本。\n") +
      rows
        .map(
          (r) =>
            name(r.d?.ID || r.op.Target) +
            " · " +
            (syncOnly && r.d?.Kind === "share" && !r.d.Follow
              ? "固定快照保留"
              : r.desc),
        )
        .join("\n") +
      "\n已下载、截图、RSS 和外部副本无法召回，请另行联系托管方清理。",
    true,
  );
}
</script>
<template>
  <div class="tabs history-jumps" role="group" aria-label="查看记录">
    <button @click="inspect(filter)">按来源核对</button>
    <button @click="activity?.focus()">版本与活动</button>
  </div>
  <section class="panel">
    <div class="bar">
      <h2>待处理</h2>
      <button @click="go('同步与设备')">管理设备</button>
    </div>
    <div v-if="problems.length" class="nested">
      <h3>需要核对的来源变化</h3>
      <p>仅显示最近一次联机核对。无法读取不代表删除，当前副本可能仍可阅读。</p>
      <div
        class="issue"
        v-for="x in problems"
        :key="x.device.ID + x.Target + x.Source"
      >
        <strong
          >{{ reasons[x.Reason] || "请核对来源" }} ·
          {{
            sourceTitle(x.Source, bySource.get(x.Source) || []) || x.Source
          }}</strong
        >
        <p>
          {{ name(x.Target) }} · {{ x.device.Name }} ·
          {{ stamp(x.device.LastCheck.At) }}
        </p>
        <div class="actions">
          <button @click="inspect(x.Source)">核对此来源</button>
          <template v-if="x.Reason === 'missing'"
            ><button
              @click="withdraw(x.Source, bySource.get(x.Source) || [], true)"
            >
              仅撤同步副本</button
            ><button
              class="danger"
              @click="withdraw(x.Source, bySource.get(x.Source) || [])"
            >
              撤回全部去向
            </button></template
          >
        </div>
      </div>
    </div>
    <p v-if="!data!.Operations.length && !problems.length">
      没有待确认的任务。
    </p>
    <div v-for="o in data!.Operations" :key="o.Actor + o.ID" class="item">
      <strong
        >{{ name(o.Target) }} ·
        {{
          o.Auto && o.State === "review"
            ? "等待原设备复核稳定稿"
            : states[o.State]
        }}</strong
      >
      <p>
        {{ stamp(o.Created) }} · {{ o.Sources?.join("、") }} · {{ short(o.ID) }}
      </p>
      <div class="actions">
        <button
          class="primary"
          v-if="o.State === 'review' && !o.Auto"
          @click="
            act(
              { Action: 'query', ID: o.ID, Actor: o.Actor },
              '',
              false,
              (r) => (preview = { ...r, Actor: o.Actor }),
            )
          "
        >
          审阅候选
        </button>
        <button
          v-if="['pending_review', 'checking'].includes(o.State)"
          @click="act({ Action: 'verify', ID: o.ID })"
        >
          继续核清撤权</button
        ><button
          v-if="!['requested', 'pending_review', 'checking'].includes(o.State)"
          @click="
            act(
              { Action: 'cancel', ID: o.ID, Actor: o.Actor },
              '按原号取消尚未生效的任务？已生效部分需另行撤回。',
            )
          "
        >
          取消任务
        </button>
      </div>
    </div>
  </section>
  <section class="panel">
    <div class="bar">
      <h2>按来源核对</h2>
      <input
        ref="sourceInput"
        type="search"
        placeholder="来源 ID 或标题"
        aria-label="核对来源"
        v-model.trim="filter"
      />
    </div>
    <p>
      全撤包括未上线、暂关、回收、固定快照与在途操作。会保留非空资料集中的其他成员。
    </p>
    <button class="link" v-if="filter" @click="filter = ''">
      清除来源筛选
    </button>
    <p v-if="!groups.length" class="empty">
      {{
        filter
          ? "没有匹配的当前副本。可按完整来源 ID 另行登记撤回。"
          : "暂无来源记录。从思源提交文档后，可在这里核对每篇文章的去向。"
      }}
    </p>
    <button
      class="danger"
      v-if="!groups.length && /^[a-zA-Z0-9_-]{1,96}$/.test(filter)"
      @click="withdraw(filter, [])"
    >
      按此 ID 全撤
    </button>
    <div class="item" v-for="[src, rows] in groups" :key="src">
      <h3 v-if="sourceTitle(src, rows)">{{ sourceTitle(src, rows) }}</h3>
      <small>{{ src }}</small>
      <p v-for="(r, i) in rows" :key="i">
        {{ name(r.d?.ID || r.op.Target) }} · {{ r.p?.Title || "任务" }}
        {{ r.p ? "v" + r.p.Version : "" }} ·
        {{ states[r.d?.Status || r.op.State] }} · {{ r.desc }}
      </p>
      <div class="actions">
        <button
          @click="
            act(
              { Action: 'requireSource', Source: src },
              '登记重新核对请求？等待获准设备上线，无自动重发。',
            )
          "
        >
          请求核对</button
        ><button
          v-if="rows.some((r) => r.d && (r.d.Kind !== 'share' || r.d.Follow))"
          @click="withdraw(src, rows, true)"
        >
          仅撤同步副本</button
        ><button class="danger" @click="withdraw(src, rows)">
          撤回全部去向
        </button>
      </div>
    </div>
  </section>
  <section class="panel">
    <div class="bar">
      <h2 tabindex="-1" ref="activity">版本与活动</h2>
      <button
        v-if="filter || actor || station || outcome || since"
        class="link"
        @click="resetFilters"
      >
        重置所有筛选
      </button>
    </div>
    <p v-if="filter">同时按来源 ID 筛选活动 · {{ filter }}</p>
    <div class="fields">
      <label
        >操作者<select v-model="actor">
          <option value="">所有设备</option>
          <option value="author">作者</option>
          <option v-for="d in data!.Devices" :key="d.ID" :value="d.ID">
            {{ d.Name }}
          </option>
        </select></label
      >
      <label
        >目的地<select v-model="station">
          <option value="">全部</option>
          <option v-for="d in data!.Dest" :key="d.ID" :value="d.ID">
            {{ name(d.ID) }}
          </option>
        </select></label
      >
      <label
        >结果<select v-model="outcome">
          <option value="">全部</option>
          <option
            v-for="s in new Set<string>(
              (data!.Events || []).map((e: Row) => e.Result),
            )"
            :key="s"
            :value="s"
          >
            {{ states[s] || s }}
          </option>
        </select></label
      >
      <label>开始日期<input type="date" v-model="since" /></label>
    </div>
    <details>
      <summary>预览脱敏诊断</summary>
      <p>
        只导出当前筛选内的时间、操作、结果和版本。设备、去向与稿件用本次报告内的序号替代。
      </p>
      <pre>{{ JSON.stringify(diagnostic, null, 2) }}</pre>
      <div class="actions">
        <button @click="copy(JSON.stringify(diagnostic))">复制诊断</button>
        <button @click="downloadReport">下载诊断</button>
      </div>
    </details>
    <p v-if="!events.length">
      {{
        filter || actor || station || outcome || since
          ? "没有符合筛选条件的活动。"
          : "还没有活动记录。"
      }}
    </p>
    <div v-for="(e, i) in events" :key="i" class="event">
      <strong>{{ actions[e.Action] || e.Action }}</strong>
      <span>{{ states[e.Result] || e.Result }}</span>
      <span
        >{{
          e.Actor === "author"
            ? "作者"
            : e.Actor === "system"
              ? "平台"
              : short(e.Actor)
        }}
        · {{ name(e.Target) }} {{ e.Source }}
        {{ e.Version ? "v" + e.Version : "" }}</span
      >
      <small>{{ stamp(e.At) }}</small>
    </div>
  </section>
</template>
