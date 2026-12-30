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
  go,
} from "./service";
const code = ref<Row>({}),
  device = ref(""),
  where = ref("new"),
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
  cap.value = [...(g?.Rights || [])];
  boundary.value = (place === "new" ? g?.Roots : g?.Members)?.join(" ") || "";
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
function grant() {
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
      (where.value === "new" ? "新建独立分享" : name(where.value)) +
      "\n范围 " +
      (boundary.value || "整个来源域") +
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
    "仅" +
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
      打开桌面插件，填写
      <code>{{ data!.Settings.Base }}</code>
      并申请配对。对照两端设备名称、时间和配对码后批准，再分配权限。授权仅限当前来源域。
    </p>
    <p v-if="data!.Contract">
      <small
        >平台协议 {{ data!.Contract.Major }}.{{ data!.Contract.Minor }} ·
        内容格式 {{ data!.Contract.Content }} · 来源规则
        {{
          data!.Contract.Rules
        }}。如插件提示不兼容，请更新到配套版本再配对。停站、撤回和设备撤权仍可在此后台完成。</small
      >
    </p>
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
        申请 {{ stamp(d.Created) }} · 最近联系 {{ stamp(d.Online) }} · 有效至
        {{ stamp(d.Until) }} · 最近核对 {{ stamp(d.LastCheck?.At) }} · 待核
        {{ d.LastCheck?.Issues?.length || 0 }}
      </p>
      <div class="actions" v-if="d.Status === 'pending' && d.Until > data!.Now">
        <input
          aria-label="配对码"
          v-model.trim="code[d.ID]"
          placeholder="输入插件显示的配对码"
        /><button class="primary" @click="setStatus(d, 'active')">
          批准配对
        </button>
      </div>
      <div class="actions" v-if="d.Status !== 'revoked'">
        <template v-if="d.Status === 'active'"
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
              {{ name(a.ID) }} · {{ short(a.ID) }}
            </option>
          </select></label
        >
        <label
          >{{
            where === "new"
              ? "限制可选来源根 ID，留空允许整个来源域"
              : "仅查看指定成员 ID，留空允许整处审阅"
          }}<input placeholder="多个 ID 用空格分隔" v-model="boundary"
        /></label>
        <p v-if="boundary && where !== 'new'">
          部分成员授权只提供所选状态，变更与完整预览须到后台。
        </p>
        <div class="fields">
          <label v-for="key in options" :key="key" class="check"
            ><input type="checkbox" v-model="cap" :value="key" />{{
              rights[key]
            }}</label
          >
        </div>
        <p>
          提交需要查看与预览。更新不会授予移除权。移空、批量清空或立即到期还须另授整链撤销权。授予撤销后可直接结束整条链接。
        </p>
        <button class="primary">保存授权</button>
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
  <section class="panel">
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
  <section class="panel">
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
        {{ s.Root }} · {{ states[s.Mode] }} · {{ short(s.Owner) || "尚未指定" }}
      </p>
    </div>
  </section>
</template>
