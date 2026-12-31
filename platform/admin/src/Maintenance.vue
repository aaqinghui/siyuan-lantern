<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import {
  ask,
  data,
  error,
  post,
  refresh,
  run,
  sites,
  stamp,
  short,
  type Row,
} from "./service";
const selected = ref(""),
  plan = ref<Row>(),
  job = ref<Row>(),
  review = ref<HTMLHeadingElement>(),
  interrupted = ref(false);
const active = computed(
  () =>
    job.value?.State === "running" ||
    interrupted.value ||
    data.value?.Maintenance.Checking,
);
const names: Record<string, string> = {
  backup: "全量备份",
  drill: "只读演练",
  restore: "实际恢复",
};
const gib = (bytes: number) => (bytes / 1073741824).toFixed(2) + " GiB";
let timer: number | undefined;
let disposed = false;
onUnmounted(() => {
  disposed = true;
  clearTimeout(timer);
});
function follow(row: Row) {
  if (disposed || !row?.ID) return;
  clearTimeout(timer);
  job.value = row;
  interrupted.value = false;
  plan.value = undefined;
  if (
    row.State === "running" ||
    (row.Action === "drill" && row.State === "done")
  )
    void check(row.ID);
}
watch(
  () => data.value?.Maintenance?.Job?.ID,
  (id) => {
    if (id && job.value?.ID !== id) follow(data.value!.Maintenance.Job);
  },
  { immediate: true },
);
async function check(id: string) {
  if (disposed || id !== job.value?.ID) return;
  clearTimeout(timer);
  try {
    const res = await post({ Action: "maintenanceStatus", ID: id });
    if (disposed || id !== job.value?.ID || res.Job.ID !== id) return;
    const j = res.Job,
      r = res.Result;
    interrupted.value = false;
    job.value = j;
    if (data.value?.Maintenance) data.value.Maintenance.Job = j;
    if (j.State === "running") {
      timer = window.setTimeout(() => void check(id), 1500);
      return;
    }
    if (j.State === "done" && j.Action === "drill" && r?.Plan) {
      if (data.value?.Maintenance && r.Drill)
        data.value.Maintenance.Drill = r.Drill;
      plan.value = {
        ...r,
        Rows: Array.isArray(r.Rows) ? r.Rows : [],
        Target: j.Target,
        Backup: j.Backup,
      };
      selected.value = j.Target;
      await nextTick();
      review.value?.focus();
    } else if (j.Action !== "drill" || j.State !== "done") {
      await refresh();
    }
  } catch (e: any) {
    if (e.status === 401) {
      error.value = "管理会话已失效。请重新登录，在维护中核对最后一次结果。";
      return;
    }
    if (!disposed && id === job.value?.ID) interrupted.value = true;
  }
}
async function reconnect() {
  await refresh();
  if (!data.value || disposed) return;
  const last = data.value.Maintenance.Job;
  if (!last?.ID) {
    interrupted.value = false;
    job.value = undefined;
    error.value =
      "平台尚无该任务的记录。请核对最近有效恢复点与在线状态后再操作。";
    return;
  }
  follow(last);
}
async function start(body: Row, question: string) {
  if (active.value) return;
  const proof = await ask(question, true);
  if (proof === null || disposed) return;
  const ID = "mjob-" + crypto.randomUUID();
  await run(async () => {
    try {
      const res = await post({
        ...body,
        ID,
        Reauth: proof,
        Mode: "background",
      });
      if (!res.Job?.ID) throw Error("未取得维护操作号。请刷新核对结果。");
      follow(res.Job);
      if (data.value?.Maintenance) data.value.Maintenance.Job = res.Job;
    } catch (e: any) {
      if (e.known) throw e;
      const pending = {
        ID,
        Action: body.Action,
        State: "running",
        Phase: "结果待核实",
        Started: Date.now(),
      };
      job.value = pending;
      if (data.value?.Maintenance) data.value.Maintenance.Job = pending;
      interrupted.value = true;
    }
  });
}
function drill(id: string) {
  void start(
    { Action: "drill", Target: selected.value, Backup: id },
    "只读演练不会替换在线内容或授权。确认核验该恢复点？",
  );
}
function restore() {
  const p = plan.value!;
  void start(
    {
      Action: "restore",
      Backup: p.Backup,
      Target: p.Target,
      Confirm: p.Plan,
      Revision: p.Revision,
      Terminate: true,
    },
    "先验证前置备份，再按下列 " +
      p.Rows.length +
      " 项差异恢复。" +
      (p.Target
        ? "只处理所选站点，恢复后保持停用。"
        : "全平台恢复将退出会话，设备须重新审批，所有入口须复核。") +
      "旧任务作废，自动同步需重新开启。",
  );
}
</script>
<template>
  <section v-if="data?.Maintenance?.Mode === 'disabled'" class="panel">
    <h2>存储与数据风险</h2>
    <p>
      数据卷可用 <span class="capacity">{{ gib(data.Maintenance.Free) }}</span>
    </p>
    <p role="alert">
      此实例不生成备份。磁盘损坏无法恢复数据。连续性记录只能核对提交，不能重建内容。
    </p>
  </section>
  <template v-else>
    <section class="panel">
      <div class="bar">
        <h2>存储与备份</h2>
        <button
          class="primary"
          :disabled="active"
          @click="
            start(
              { Action: 'backup' },
              '生成加密全备并逐项回读？验证后按保留份数轮转。',
            )
          "
        >
          立即备份
        </button>
      </div>
      <p>
        数据卷可用
        <span class="capacity">{{ gib(data!.Maintenance.Free) }}</span> ·
        备份卷可用
        <span class="capacity">{{ gib(data!.Maintenance.BackupFree) }}</span>
      </p>
      <dl class="backup-dates">
        <div>
          <dt>最近有效备份</dt>
          <dd>
            {{
              data!.Maintenance.Valid
                ? stamp(data!.Maintenance.Valid)
                : "暂无有效备份"
            }}
          </dd>
        </div>
        <div v-if="data!.Maintenance.Attempt">
          <dt>最近尝试</dt>
          <dd>{{ stamp(data!.Maintenance.Attempt) }}</dd>
        </div>
        <div v-if="data!.Maintenance.Drill">
          <dt>上次演练</dt>
          <dd>{{ stamp(data!.Maintenance.Drill) }}</dd>
        </div>
      </dl>
      <p v-if="data!.Maintenance.Error" role="alert">
        {{ data!.Maintenance.Error }}
      </p>
      <div v-if="job?.ID" class="nested job-result" aria-live="polite">
        <div class="bar">
          <strong>{{ names[job.Action] }}</strong><span
            class="badge"
            :class="{ on: job.State === 'done' }"
            >{{ interrupted ? "待核实" : job.Phase }}</span
          >
        </div>
        <p>
          <small
            >任务 {{ short(job.ID.slice(5)) }} · {{ stamp(job.Started) }}</small
          >
        </p>
        <template v-if="interrupted">
          <p role="alert">进度连接中断，请先核对原操作。不要重复备份或恢复。</p>
          <button @click="check(job.ID)">核对原任务</button>
          <button @click="reconnect">刷新维护记录</button>
        </template>
        <template v-else-if="job.State === 'running'">
          <progress
            v-if="job.Total"
            :value="job.Completed"
            :max="job.Total"
            aria-label="已处理对象"
          ></progress>
          <p v-if="job.Total">
            已复制 {{ job.Completed }} / {{ job.Total }} 个对象
          </p>
          <p>可离开此页。返回维护时会继续核对，关闭页面不会取消任务。</p>
        </template>
        <template v-else>
          <p :role="job.State === 'done' ? 'status' : 'alert'">
            {{ job.Message }}
          </p>
          <p v-if="job.Before">恢复前安全点 · {{ short(job.Before) }}</p>
          <p v-if="job.State === 'done' && job.Action === 'drill' && !plan">
            实际恢复前请重新演练，核对最新差异。
          </p>
        </template>
      </div>
      <p>
        全备覆盖已送达的当前版、附件、站点设置和授权记录。请在独立位置保管备份密钥。周期和份数在平台设置中调整。
      </p>
    </section>
    <section class="panel">
      <h2>恢复点</h2>
      <p v-if="data!.Maintenance.Points?.length">
        先选择范围并进行只读演练，核对差异后再决定是否恢复。
      </p>
      <p v-if="data!.Maintenance.Checking" role="status">
        正在逐个核验本地恢复点。核验结束后请刷新状态，期间仍可管理站点和分享。
      </p>
      <p v-else-if="!data!.Maintenance.Points?.length" class="empty">
        还没有通过校验的恢复点。请先检查容量并备份。
      </p>
      <label v-if="data!.Maintenance.Points?.length" class="drill-scope"
        >演练范围<select
          v-model="selected"
          :disabled="active"
          @change="plan = undefined"
        >
          <option value="">全平台</option>
          <option v-for="d in sites" :key="d.ID" :value="d.ID">
            {{ d.Name }} · {{ short(d.ID) }}
          </option>
        </select></label
      >
      <div class="item bar" v-for="p in data!.Maintenance.Points" :key="p.Name">
        <div>
          <strong>{{ stamp(p.At) }} · {{ short(p.Name) }}</strong>
          <p>{{ p.Objects }} 个对象 · {{ p.Bytes }} B · 提交 {{ p.Seq }}</p>
        </div>
        <button :disabled="active" @click="drill(p.Name)">只读演练</button>
      </div>
      <div class="nested" v-if="plan">
        <h3 tabindex="-1" ref="review">演练差异 · {{ short(plan.Backup) }}</h3>
        <p v-if="!plan.Rows.length">
          未返回成员差异。请核对演练范围与当前恢复点，恢复会暂停同步。
        </p>
        <p v-for="(row, i) in plan.Rows" :key="i">{{ row }}</p>
        <button
          v-if="plan.Rows.length"
          class="danger"
          :disabled="active"
          @click="restore"
        >
          复核并实际恢复
        </button>
      </div>
    </section>
  </template>
</template>
<style scoped>
.capacity {
  white-space: nowrap;
}
.job-result progress {
  width: 100%;
  height: 12px;
  accent-color: var(--accent);
}
.job-result p:last-child {
  margin-bottom: 0;
}
h3:focus {
  outline: 2px solid var(--accent);
  outline-offset: 4px;
  border-radius: 3px;
}
</style>
