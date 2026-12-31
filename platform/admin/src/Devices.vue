<script setup lang="ts">
import { ref, computed } from "vue";
import {
  act,
  data,
  states,
  stamp,
  short,
  rights,
  values,
  ids,
  type Row,
  name,
  grantLabel,
  dest,
  go,
} from "./service";
const code = ref<Row>({}),
  device = ref(""),
  where = ref("new"),
  exact = ref(false),
  single = ref(""),
  cap = ref<string[]>([]),
  boundary = ref(""),
  root = ref(""),
  exclude = ref(""),
  watcher = ref(""),
  category = ref("restriction");
const dev = computed<Row>(() =>
  data.value!.Devices.find((d: Row) => d.ID === device.value),
);
const options = computed<string[]>(() =>
  where.value === "new"
    ? ["view", "preview", "create"]
    : [
        "view",
        "preview",
        "publish",
        "update",
        "sync",
        ...(data.value!.Dest.find((a: Row) => a.ID === where.value)?.Kind ===
        "share"
          ? ["protect", "remove", "revoke"]
          : ["withdraw"]),
      ],
);
function change(id: string, place: string) {
  device.value = id;
  where.value = place;
  const g = dev.value?.Grants[place];
  exact.value = place === "new" && !!g?.Members?.length;
  single.value = (exact.value ? g?.Members?.[0] : "") || "";
  cap.value = [...(g?.Rights || [])];
  boundary.value = (place === "new" ? g?.Roots : g?.Members)?.join(" ") || "";
}
function onlyOne(d: Row, pairing = false, requested = false) {
  const id = (pairing || requested ? d.Requested : single.value)?.trim();
  if (!/^[0-9]{14}-[a-z0-9]{7}$/.test(id || "")) return;
  const current = d.Grants.new;
  act(
    pairing
      ? {
          Action: "device",
          Mode: "active",
          Actor: d.ID,
          Code: code.value[d.ID],
          Approved: true,
          Source: id,
        }
      : {
          Action: "grant",
          Actor: d.ID,
          Target: "new",
          Epoch: current?.Epoch || 0,
          Approved: requested,
          Revision: d.RequestedAt || 0,
          Grant: { Rights: ["view", "preview", "create"], Members: [id] },
        },
    d.Name +
      " · " +
      short(d.ID) +
      "\n仅允许为文档 " +
      id +
      " 创建固定分享，不包含子文档。可查看、审阅预览并新建链接，不能更新旧链接或自动同步。\n" +
      (pairing
        ? "配对与授权同时生效，有效期 24 小时。"
        : "将替换这台设备的新建分享范围，其他去向权限不变，有效至 " +
          stamp(d.Until) +
          "。") +
      "批准后仍需从思源发布。",
    true,
    () => {
      device.value = "";
      code.value[d.ID] = "";
    },
  );
}
function setStatus(d: Row, mode: string) {
  act(
    { Action: "device", Actor: d.ID, Mode: mode, Code: code.value[d.ID] },
    mode === "active"
      ? "核对设备名称、请求时间和配对码。批准 " +
          d.Name +
          " 连接 24 小时？操作权限需另行设置。"
      : "确认" +
          (mode === "revoked" ? "撤销" : "暂停") +
          "设备 " +
          d.Name +
          "？尚未生效的任务会停止，已有读者副本不变。",
    true,
  );
}
function clearExact() {
  const d = dev.value;
  act(
    {
      Action: "grant",
      Actor: d.ID,
      Target: "new",
      Epoch: d.Grants.new?.Epoch || 0,
      Grant: { Rights: [] },
    },
    "停止 " + d.Name + " 的单篇分享授权？已有链接不受影响。",
    true,
    () => {
      device.value = "";
    },
  );
}
function grant() {
  if (exact.value && where.value === "new" && cap.value.length)
    return onlyOne(dev.value);
  const g = dev.value.Grants[where.value],
    list = ids(boundary.value);
  act(
    {
      Action: "grant",
      Actor: device.value,
      Target: where.value,
      Epoch: g?.Epoch || 0,
      Grant: {
        Rights: cap.value,
        Members: where.value === "new" ? [] : list,
        Roots: where.value === "new" ? list : [],
      },
    },
    "设备 " +
      dev.value.Name +
      " · " +
      (where.value === "new"
        ? "新建独立分享"
        : grantLabel(dest(where.value)!)) +
      "\n范围 " +
      (boundary.value
        ? boundary.value +
          (where.value === "new" ? "（含子文档）" : "（仅查看所选成员）")
        : where.value === "new"
          ? "整个来源域"
          : "整个去向") +
      " · 有效至 " +
      stamp(dev.value.Until) +
      "\n" +
      (cap.value.map((x) => rights[x]).join("、") || "清空该范围的授权") +
      "。旧确认将作废。",
    true,
  );
}
function manual(sc: Row) {
  const old = dev.value.Grants[where.value]?.Manual?.[sc.Root];
  act(
    {
      Action: "manualScope",
      Actor: device.value,
      Target: where.value,
      Root: sc.Root,
      Epoch: old?.Epoch || 0,
      Approved: !!old?.Denied,
    },
    dev.value.Name +
      " · " +
      grantLabel(dest(where.value)!) +
      " · " +
      sc.Root +
      " · 有效至 " +
      stamp(dev.value.Until) +
      "。仅" +
      (old?.Denied ? "恢复" : "停止") +
      "此根的人工发布。其他范围及自动任务保持当前授权。",
    true,
  );
}
function rule(old?: Row) {
  act(
    {
      Action: "observeRule",
      Observer: old
        ? { ...old, Device: "" }
        : {
            Root: root.value,
            Class: category.value,
            Device: watcher.value,
            Exclude: ids(exclude.value),
          },
    },
    old
      ? "停止此观察授权？已确认的限制保持有效。"
      : "信任此设备在所选范围内核对来源事实？明确失权会关闭所有受影响的同步副本，包括已暂停的范围。",
    true,
  );
}
</script>
<template>
  <section class="panel">
    <h2>连接思源</h2>
    <p>
      在思源「灯台」填入
      <code>{{
        data!.Settings.Base
      }}</code>，核对配对码后批准。仅需分享一篇时，优先选择单篇授权。
    </p>
    <details v-if="data!.Contract">
      <summary>连接与兼容性</summary>
      <p>
        <small
          >平台协议 {{ data!.Contract.Major }}.{{ data!.Contract.Minor }} ·
          内容格式 {{ data!.Contract.Content }} · 来源规则
          {{
            data!.Contract.Rules
          }}。如插件提示不兼容，请更新到配套版本再配对。停站、撤回和设备撤权仍可在此后台完成。</small
        >
      </p>
    </details>
    <div v-if="!data!.Devices.length" class="empty">
      还没有设备申请。请从思源顶栏打开「灯台」。
    </div>
    <div v-for="d in data!.Devices" :key="d.ID" class="item">
      <div class="bar">
        <strong>{{ d.Name }} · {{ short(d.ID) }}</strong
        ><span class="badge">{{
          d.Until <= data!.Now && d.Status !== "revoked"
            ? "已过期"
            : states[d.Status]
        }}</span>
      </div>
      <p>
        申请 {{ stamp(d.Created) }} · 有效至 {{ stamp(d.Until)
        }}<template v-if="d.Online"> · 最近联系 {{ stamp(d.Online) }}</template
        ><template v-if="d.LastCheck?.At">
          · 最近核对 {{ stamp(d.LastCheck.At) }}</template
        ><template v-if="d.LastCheck?.Issues?.length">
          · 待核 {{ d.LastCheck.Issues.length }}</template
        >
      </p>
      <div
        v-if="d.Status === 'pending' && d.Requested && d.Until > data!.Now"
        class="one-note"
      >
        <strong>只分享本文</strong>
        <p>仅此文档的固定快照，不含子文档。不会自动发布。</p>
        <small>请与思源显示的文档 ID 对照　{{ d.Requested }}</small>
      </div>
      <div class="actions" v-if="d.Status === 'pending' && d.Until > data!.Now">
        <input
          aria-label="配对码"
          v-model.trim="code[d.ID]"
          placeholder="输入插件显示的配对码"
        /><button
          v-if="d.Requested"
          class="primary"
          :disabled="!code[d.ID]"
          @click="onlyOne(d, true)"
        >
          批准配对并仅授权本文</button
        ><button
          :class="{ primary: !d.Requested }"
          @click="setStatus(d, 'active')"
        >
          {{ d.Requested ? "仅配对，暂不授权" : "批准配对" }}
        </button>
      </div>
      <div class="actions" v-if="d.Status !== 'revoked'">
        <template v-if="d.Status === 'active' && d.Until > data!.Now">
          <p v-if="d.Grants.new?.Members?.length" class="one-note">
            已授权单篇分享 · {{ d.Grants.new.Members[0] }}
          </p>
          <div
            class="one-note"
            v-if="
              d.Requested &&
              !d.Grants.new?.Members?.includes(d.Requested) &&
              (!d.Grants.new?.Rights?.length || d.RequestedAt)
            "
          >
            <p>
              {{ d.RequestedAt ? "本次申请的文档" : "配对时申请的文档" }} ·
              {{ d.Requested }}
            </p>
            <p>仅限此文档，不含子文档。替换新建分享范围，其他去向权限不变。</p>
            <button class="primary" @click="onlyOne(d, false, true)">
              {{
                d.RequestedAt ? "仅授权本次申请的文档" : "仅授权配对时的文档"
              }}
            </button>
          </div>
        </template>
        <template v-if="d.Status === 'active' && d.Until > data!.Now"
          ><button @click="change(d.ID, 'new')">配置授权</button
          ><button @click="setStatus(d, 'paused')">暂停设备</button></template
        ><button v-if="d.Status === 'paused'" @click="setStatus(d, 'active')">
          复核后恢复</button
        ><button class="danger" @click="setStatus(d, 'revoked')">
          {{ d.Status === "pending" ? "拒绝配对" : "撤销设备" }}
        </button>
      </div>
      <form
        v-if="d.ID === device && d.Status === 'active'"
        class="nested"
        @submit.prevent="grant"
      >
        <label
          >目的地<select
            :value="where"
            @change="change(d.ID, ($event.target as HTMLSelectElement).value)"
          >
            <option value="new">新建分享（不含现有链接）</option>
            <option v-for="a in data!.Dest" :key="a.ID" :value="a.ID">
              {{ grantLabel(a) }}
            </option>
          </select></label
        >
        <p v-if="where !== 'new' && dest(where)" class="one-note">
          {{ grantLabel(dest(where)!) }}
        </p>
        <label v-if="where === 'new'" class="check"
          ><input
            type="checkbox"
            v-model="exact"
            @change="cap = exact ? ['view', 'preview', 'create'] : []"
          />仅授权本文，不含子文档</label
        >
        <label v-if="exact && where === 'new'"
          >当前文档 ID<input
            v-model.trim="single"
            required
            pattern="[0-9]{14}-[a-z0-9]{7}"
        /></label>
        <p v-if="exact">
          仅能查看、审阅预览和新建这一篇的固定分享。其他文章和已有链接均不授权。
        </p>
        <label v-else
          >{{
            where === "new"
              ? "限制可选来源根 ID（含子文档），留空允许整个来源域"
              : "仅查看指定成员 ID，留空允许整处审阅"
          }}<input placeholder="多个 ID 用空格分隔" v-model="boundary"
        /></label>
        <p v-if="boundary && where !== 'new'">
          部分成员授权只提供所选状态，变更与完整预览须到后台。
        </p>
        <div v-if="!exact" class="fields">
          <label v-for="key in options" :key="key" class="check"
            ><input type="checkbox" v-model="cap" :value="key" />{{
              rights[key]
            }}</label
          >
        </div>
        <p v-if="!exact">
          提交需要查看与预览。更新不会授予移除权。移空、批量清空或立即到期还须另授整链撤销权。授予撤销后可直接结束整条链接。
        </p>
        <button class="primary">{{ exact ? "仅授权本文" : "保存授权" }}</button>
        <button
          v-if="exact && dev.Grants.new?.Members?.length"
          type="button"
          @click="clearExact"
        >
          清空单篇授权
        </button>
        <div v-if="where !== 'new' && dev.Grants[where]" class="item">
          <h3>按根调整人工发布权</h3>
          <p
            v-for="sc in values(
              data!.Dest.find((a: Row) => a.ID === where)?.Scopes,
            )"
            :key="sc.Root"
          >
            {{ sc.Root }}
            <button type="button" @click="manual(sc)">
              {{
                dev.Grants[where].Manual?.[sc.Root]?.Denied
                  ? "恢复人工发布"
                  : "停用此根人工发布"
              }}
            </button>
          </p>
        </div>
      </form>
    </div>
  </section>
  <details class="panel advanced-sync">
    <summary>高级设置 · 来源观察与同步范围</summary>
    <section>
      <h2>来源观察授权</h2>
      <p>
        独立指定三类事实的可信设备。位置观察会在设备本地核对已发布文档对应的新删除历史目录，仅使用目录元数据，不读取历史正文。自动同步要求三类均唯一匹配，重叠时请用分界排除子树。缺失和读失败不会自动删除线上材料。
      </p>
      <div
        v-for="r in values(data!.Observers).filter((r) => r.Device)"
        :key="r.ID"
        class="item"
      >
        {{ r.Root }} ·
        {{
          (
            {
              path: "新建与位置",
              private: "私密限制",
              restriction: "草稿与排除",
            } as Row
          )[r.Class]
        }}
        · {{ short(r.Device) }} · 排除
        {{ r.Exclude?.join("、") || "无" }}
        <button @click="rule(r)">停止观察</button>
      </div>
      <form @submit.prevent="rule()">
        <div class="fields">
          <label
            >观察设备<select required v-model="watcher">
              <option value="">选择已批准设备</option>
              <option
                v-for="d in data!.Devices.filter(
                  (d: Row) => d.Status === 'active',
                )"
                :key="d.ID"
                :value="d.ID"
              >
                {{ d.Name }} · {{ short(d.ID) }}
              </option>
            </select></label
          >
          <label
            >事实类别<select v-model="category">
              <option value="restriction">草稿与排除</option>
              <option value="path">新建与位置</option>
              <option value="private">私密限制</option>
            </select></label
          >
          <label>笔记本或文档根 ID<input v-model.trim="root" required /></label
          ><label>排除子树 ID<input v-model="exclude" /></label>
        </div>
        <button>新增观察授权</button>
      </form>
    </section>
    <section>
      <h2>同步范围</h2>
      <p>
        接管仅影响所选范围的自动任务。保留或撤销原设备人工权限，请分别在上方配置。
      </p>
      <div
        v-for="a in data!.Dest.filter((a: Row) => values(a.Scopes).length)"
        :key="a.ID"
        class="item"
      >
        <button @click="go(a.Kind === 'share' ? '独立分享' : '站点', a.ID)">
          {{ name(a.ID) }} ↗
        </button>
        <p v-for="s in values(a.Scopes)" :key="s.Root">
          {{ s.Root }} · {{ states[s.Mode] }} ·
          {{ short(s.Owner) || "尚未指定" }}
        </p>
      </div>
    </section>
  </details>
</template>

<style scoped>
.advanced-sync > summary {
  font-weight: 550;
}
.advanced-sync section {
  margin: 18px 0;
}
.panel,
.item,
.nested,
.fields,
.actions {
  min-width: 0;
  overflow-wrap: anywhere;
}
.one-note {
  background: var(--soft);
  padding: 12px 16px;
  border-radius: 8px;
  margin: 12px 0;
  line-height: 1.6;
}
.one-note p {
  margin: 3px 0;
}
.actions > input {
  flex: 1 1 155px;
  min-width: 0;
}
.actions > button {
  white-space: normal;
}
@media (max-width: 560px) {
  .panel .fields {
    grid-template-columns: minmax(0, 1fr);
  }
  .actions {
    align-items: stretch;
  }
  .actions > * {
    min-width: 0;
    max-width: 100%;
  }
  .nested input:not([type="checkbox"]),
  .nested select {
    min-width: 0;
    width: 100%;
  }
}
</style>
