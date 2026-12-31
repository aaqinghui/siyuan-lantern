<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  type Row,
  act,
  current,
  data,
  go,
  kinds,
  linkTail,
  states,
  values,
  name,
  stamp,
  short,
  copy,
  filter,
  actionFor,
  preview,
  ids,
} from "./service";
import Glyph from "./Glyph.vue";
import PolicyFields from "./PolicyFields.vue";
const tab = ref("内容"),
  edit = ref<Row>({}),
  article = ref<Row>(),
  challenge = ref<Row>(),
  selected = ref<string[]>([]),
  removed = ref<string[]>([]),
  secret = ref(""),
  end = ref(""),
  when = ref("fixed"),
  exclude = ref(""),
  owners = ref<Row>({}),
  modes = ref<Row>({});
const d = current;
const pages = computed<Row[]>(
  () =>
    d.value?.Pages.filter((p: Row) =>
      [p.Title, p.Source, p.Alias].join(" ").includes(filter.value),
    ) || [],
);
watch(
  d,
  () => {
    const a = d.value;
    edit.value = a
      ? JSON.parse(JSON.stringify(a))
      : {
          Kind: "wiki",
          Name: "",
          Intro: "",
          Note: "",
          Icon: "册",
          Color: "pine",
          URL: "",
          Home: "",
          Policy: { Discover: "on", Index: "off", Feed: "off" },
        };
    selected.value =
      a?.Pages.filter((p: Row) => p.Approved && !p.Hold).map(
        (p: Row) => p.Source,
      ) || [];
    removed.value = [];
    exclude.value = a?.Exclude?.join(" ") || "";
    article.value = undefined;
    challenge.value = undefined;
    secret.value = "";
    for (const sc of values(a?.Scopes)) {
      owners.value[sc.Root] = sc.Owner;
      modes.value[sc.Root] = sc.Mode;
    }
  },
  { immediate: true },
);
function homeTitle(site: Row) {
  const p = site.Pages?.find((item: Row) => item.Source === site.Home);
  if (!p) return "默认目录或文章列表";
  if (
    !p.Approved ||
    p.Hold ||
    site.Policy.Discover !== "on" ||
    p.Policy?.Discover === "off"
  )
    return p.Title + "（当前条件下不显示此文）";
  return p.Title;
}
const policyText = (site: Row) =>
  site.Policy.Discover !== "on"
    ? "关闭发现"
    : [
        "站内发现",
        site.Policy.Index === "on" ? "外部收录" : "",
        site.Kind === "blog" && site.Policy.Feed === "on" ? "RSS 订阅" : "",
      ]
        .filter(Boolean)
        .join("、");
const isShare = computed(() => d.value?.Kind === "share");
function save() {
  const {
    Kind,
    Name,
    Intro,
    Note,
    Icon,
    Color,
    URL,
    Home,
    Policy,
    Keep,
    Reuse,
  } = edit.value;
  act(
    {
      Action: d.value ? "editSite" : "site",
      Target: d.value?.ID,
      Revision: d.value?.Revision,
      Name,
      Intro,
      Note,
      Kind,
      Icon,
      Color,
      Home,
      Policy,
      URL,
      Keep,
      Reuse,
      Challenge: challenge.value?.Challenge,
    },
    d.value
      ? "确认更新「" +
          Name +
          "」？" +
          (d.value.Status === "live"
            ? "保存后立即影响在线站点。"
            : "站点仍未开放。") +
          "\n入口 " +
          (URL || "自动分配") +
          (d.value.URL !== URL
            ? Keep
              ? "，保留旧址跳转"
              : "，旧址关闭"
            : "") +
          "\n首页 " +
          homeTitle(edit.value) +
          "\n发现范围 " +
          policyText(edit.value)
      : "保存为草拟站点？不会立即公开。",
    false,
    (r) => {
      go("站点", r.Target);
      tab.value = "内容";
    },
  );
}
function doAction(
  action: string,
  message: string,
  fields: Row = {},
  verify = false,
) {
  const a = d.value!;
  act(
    actionFor(a, action, fields),
    a.Name + " · " + a.URL + "\n" + message,
    verify,
  );
}
function savePage() {
  const a = article.value!;
  doAction("article", "更新《" + a.Title + "》的导航、别名和可见范围？", {
    Source: a.Source,
    Name: a.Override,
    Policy: a.Policy,
    Position: a.Sequence - 1,
    Mode: a.ManualOrder ? "fixedOrder" : "sourceOrder",
    Pin: a.Pinned,
    Approved: a.Approved,
    Alias: a.Alias,
    Keep: a.Keep,
  });
}
function revoke() {
  const a = d.value!,
    left = a.Pages.length - removed.value.length;
  doAction(
    "remove",
    "移除 " +
      removed.value.length +
      " 篇，剩余 " +
      left +
      " 篇。" +
      (left === 0 && isShare.value ? "将撤销整条分享。" : "") +
      "原深链和专属附件会关闭，已下载材料不能召回。",
    { Sources: removed.value, Terminate: left === 0 },
  );
}
function protect() {
  const a = d.value!,
    deadline =
      when.value === "forever"
        ? 0
        : when.value === "now"
          ? Date.now()
          : Date.parse(end.value);
  const immediate = deadline > 0 && deadline <= Date.now();
  doAction(
    "protect",
    "原截止 " +
      (a.Deadline ? stamp(a.Deadline) : "永久") +
      "。" +
      (immediate
        ? "将立即到期，不能重新开放。"
        : "改为 " +
          (deadline ? stamp(deadline) : "永久") +
          "。延期将扩大访问。缩期使旧会话失效。"),
    {
      Mode: "deadline",
      Deadline: deadline,
      Terminate: immediate,
      Extend: true,
    },
  );
}
function scope(root: string) {
  const owner = owners.value[root],
    mode = modes.value[root];
  doAction(
    "sync",
    mode === "manual"
      ? "确认暂停此范围的自动同步？当前内容仍可读，明确撤权仍执行。"
      : "确认已复核积压和基准清单，指定新负责人？只终止原设备在本范围的自动任务，人工权请在设备页另行调整。普通正文中的私人备注可能发布，编辑前请先暂停并核实。",
    { Root: root, Mode: mode, Owner: owner },
  );
}
function openPreview(p: Row) {
  act(
    actionFor(d.value!, "preview", { Source: p.Source }),
    "",
    false,
    (r) => (preview.value = r),
  );
}
const linked = (hash: string) =>
  data.value?.Dest.flatMap((a: Row) =>
    a.Pages.filter((p: Row) => p.Assets?.some((f: Row) => f.Hash === hash)).map(
      (p: Row) => name(a.ID) + " / " + p.Title + " · " + states[a.Status],
    ),
  ).join("，");
</script>
<template>
  <template v-if="d">
    <div class="destination">
      <div class="facts">
        <span class="badge" :class="{ on: d.Status === 'live' }">{{
          states[d.Status]
        }}</span>
        <span>{{ kinds[d.Kind] }} · {{ d.Pages.length }} 篇</span>
        <template v-if="isShare">
          <span>{{
            d.NeedsPassword
              ? "需重设密码"
              : d.Status !== "live" || !d.URL
                ? "无法访问"
                : d.Protected
                  ? "需要密码"
                  : "知道链接的人可读"
          }}</span>
          <span v-if="linkTail(d)">{{ linkTail(d) }}</span>
          <span>{{ d.Follow ? "跟随来源" : "固定快照" }}</span>
          <span v-if="d.Deadline">{{ stamp(d.Deadline) }} 截止</span>
          <span v-else-if="d.Status === 'live'">永久有效</span>
        </template>
        <span v-else>{{ d.Status === "live" ? policyText(d) : "未开放" }}</span>
      </div>
      <p v-if="d.Note">后台备注 · {{ d.Note }}</p>
      <div class="address" v-if="d.Status === 'live' && d.URL">
        <a target="_blank" rel="noreferrer" :href="d.URL"
          >{{ d.URL }} <Glyph name="external"
        /></a>
        <button @click="copy(d.URL)"><Glyph name="copy" />复制入口</button>
      </div>
      <p v-else-if="!isShare">预留入口 · {{ d.URL }}</p>
      <p v-else-if="d.NeedsPassword && d.Status === 'held'" class="warning">
        请在「链接保护」中设置新密码，再核对是否重新开放。
      </p>
      <div class="actions" v-if="!isShare">
        <button
          v-if="['draft', 'stopped'].includes(d.Status)"
          class="primary"
          @click="tab = '启用核对'"
        >
          核对并启用
        </button>
        <button
          v-if="d.Status === 'live'"
          @click="
            doAction(
              'stop',
              '将停止全部 ' +
                d.Pages.length +
                ' 篇、旧址、附件、搜索和订阅。同步一并暂停。',
            )
          "
        >
          停用站点
        </button>
        <button
          v-if="!['bin', 'cleaning'].includes(d.Status)"
          class="danger"
          @click="
            doAction(
              'delete',
              '关闭 ' +
                d.Pages.length +
                ' 篇及全部入口，移入回收站并保留地址 ' +
                data!.Settings.Retention +
                ' 天。',
            )
          "
        >
          移入回收站
        </button>
        <button
          v-if="d.Status === 'bin'"
          @click="doAction('restoreSite', '恢复为停用，需重新核对后启用。')"
        >
          恢复为停用
        </button>
        <button
          v-if="['bin', 'cleaning'].includes(d.Status)"
          class="danger"
          @click="
            doAction(
              'purge',
              '永久删除 ' +
                d.Pages.length +
                ' 篇及独占文件，成功后释放地址。' +
                (data?.Maintenance?.Mode === 'disabled'
                  ? '此操作不可撤销，本站没有备份。'
                  : '备份仍可能留有副本。'),
              { Terminate: true },
              true,
            )
          "
        >
          {{ d.Status === "bin" ? "永久删除" : "重试清理" }}
        </button>
      </div>
      <p v-if="d.CleanAt">
        预计清理 {{ stamp(d.CleanAt) }}，清理成功前保留地址。
      </p>
      <button
        v-if="isShare && d.Status === 'live'"
        class="danger"
        @click="
          doAction(
            'revoke',
            '撤销整条分享及 ' +
              d.Pages.length +
              ' 篇成员，所有旧深链和附件地址失效。',
            { Terminate: true },
          )
        "
      >
        撤销分享
      </button>
      <button
        v-if="isShare && d.Status === 'held' && !d.NeedsPassword"
        @click="
          doAction('reopen', '已核对现行保护、成员和资源，确认重新开放？')
        "
      >
        确认复开
      </button>
    </div>
    <div class="tabs" role="group" aria-label="管理内容">
      <button
        v-for="s in ['内容', isShare ? '链接保护' : '站点设置', '来源与同步']"
        :key="s"
        :aria-pressed="tab === s"
        @click="tab = s"
      >
        {{ s }}
      </button>
    </div>
    <section class="panel" v-if="tab === '启用核对'">
      <div class="bar">
        <h2>确认上线范围</h2>
        <button class="link" @click="tab = '内容'">返回内容</button>
      </div>
      <p>
        只开放以下勾选的合规成员。未选首页将显示目录，未勾选成员继续关闭。请先核对实际入口和来源。
      </p>
      <label class="check" v-for="p in d.Pages" :key="p.Source"
        ><input
          type="checkbox"
          :value="p.Source"
          v-model="selected"
          :disabled="!!p.Hold"
        />{{ p.Title }} · v{{ p.Version }} {{ p.Hold }}</label
      >
      <button
        class="primary"
        @click="
          doAction(
            'activate',
            '确认启用站点并开放 ' + selected.length + ' 篇内容？',
            { Selected: selected },
          );
          tab = '内容';
        "
      >
        {{
          selected.length ? "启用所选 " + selected.length + " 篇" : "启用空站"
        }}
      </button>
    </section>
    <section v-if="tab === '内容'" class="panel">
      <div class="bar">
        <h2>
          当前内容 <small v-if="pages.length">{{ pages.length }} 篇</small>
        </h2>
        <input
          v-if="d.Pages.length || filter"
          type="search"
          aria-label="筛选文章"
          placeholder="标题、来源或别名"
          v-model="filter"
        />
      </div>
      <div class="empty" v-if="!pages.length">
        <p>
          {{
            d.Pages.length
              ? "没有匹配的文章，请修改搜索词。"
              : "暂无内容。请在同步与设备中授权，再从思源选择一篇、子树或笔记本。"
          }}
        </p>
        <button v-if="filter" @click="filter = ''">清除筛选</button
        ><button v-else @click="go('同步与设备')">管理设备授权</button>
      </div>
      <div class="item document" v-for="p in pages" :key="p.Source">
        <div class="bar">
          <label class="check"
            ><input type="checkbox" v-model="removed" :value="p.Source" />{{
              p.Title
            }}</label
          ><small
            >v{{ p.Version }} ·
            {{ p.Hold || (p.Approved ? "已批准" : "待批准") }}</small
          >
        </div>
        <p>
          <small>{{ p.Source }} · 更新于 {{ stamp(p.Updated) }}</small>
        </p>
        <div class="actions">
          <button v-if="!p.Hold" @click="openPreview(p)">查看当前版</button
          ><a v-if="p.URL" :href="p.URL" target="_blank" rel="noreferrer"
            >访客直达 <Glyph name="external" /></a
          ><button v-if="p.URL" @click="copy(p.URL)">复制链接</button
          ><button
            v-if="!isShare"
            @click="
              article = {
                ...JSON.parse(JSON.stringify(p)),
                Sequence: p.Order + 1,
              }
            "
          >
            导航与权限</button
          ><button @click="go('发布记录', '', p.Source)">全部去向</button>
        </div>
        <details v-if="p.Assets?.length || p.Refs?.length">
          <summary>附件授权与引用</summary>
          <p v-for="f in p.Assets" :key="f.View">
            {{ f.Name }} · {{ f.Type }} · {{ f.Size }} B<br />同一文件的独立授权
            {{ linked(f.Hash) }}
          </p>
          <p v-for="r in p.Refs" :key="r.Source">
            {{ r.Required ? "必要依赖" : "引用" }} · {{ r.Source }}
          </p>
        </details>
        <form
          class="nested"
          v-if="article?.Source === p.Source && article"
          @submit.prevent="savePage"
        >
          <div class="fields">
            <label
              >显示标题<input
                placeholder="随思源更新"
                v-model="article.Override" /></label
            ><label
              >别名<input
                required
                pattern="[a-z0-9][a-z0-9\-]{0,62}"
                v-model="article.Alias" /></label
            ><label
              >目录顺序<input
                type="number"
                required
                v-model.number="article.Sequence"
                @input="article.ManualOrder = true"
            /></label>
          </div>
          <label class="check"
            ><input
              type="checkbox"
              v-model="article.ManualOrder"
            />固定目录顺序，优先于插件核对的序号</label
          >
          <label class="check"
            ><input
              type="checkbox"
              v-model="article.Keep"
            />改址后保留原别名跳转</label
          ><label class="check"
            ><input type="checkbox" v-model="article.Approved" />批准此文</label
          ><label v-if="d.Kind === 'blog'" class="check"
            ><input type="checkbox" v-model="article.Pinned" />置顶</label
          >
          <PolicyFields
            :policy="article.Policy"
            :upper="d.Policy"
            :blog="d.Kind === 'blog'"
          />
          <div class="actions">
            <button class="primary">保存文章设置</button
            ><button type="button" @click="article = undefined">取消</button>
          </div>
        </form>
      </div>
      <button v-if="removed.length" class="danger" @click="revoke">
        移除所选 {{ removed.length }} 篇
      </button>
    </section>
    <section
      class="panel"
      v-if="tab === '链接保护' && ['live', 'held'].includes(d.Status)"
    >
      <h2>调整访问条件</h2>
      <p>密码与链接请分开交付。改密后原地址不变，旧会话失效，期限不变。</p>
      <form
        @submit.prevent="
          doAction('protect', '更换访问密码并使旧会话失效？', {
            Mode: 'password',
            Password: secret,
          })
        "
      >
        <label
          >新访问密码<input
            type="password"
            minlength="6"
            required
            v-model="secret"
            autocomplete="new-password"
        /></label>
        <div class="actions">
          <button>设置密码</button
          ><button
            type="button"
            v-if="d.Protected"
            @click="
              doAction('protect', '移除密码后，任何持址者均可阅读。', {
                Mode: 'password',
                NoPassword: true,
                Extend: true,
              })
            "
          >
            移除密码
          </button>
        </div>
      </form>
      <form class="subsection" @submit.prevent="protect">
        <h3>有效期</h3>
        <label
          >调整截止<select v-model="when">
            <option value="fixed">指定时刻（浏览器本地时间）</option>
            <option value="forever">永久</option>
            <option value="now">立即到期</option>
          </select></label
        ><input
          v-if="when === 'fixed'"
          aria-label="截止时间"
          type="datetime-local"
          v-model="end"
          required
        /><button>确认改期</button>
      </form>
      <div class="subsection form-stack">
        <h3>分享设置</h3>
        <label>后台备注<input v-model="edit.Note" /></label
        ><label class="check"
          ><input type="checkbox" v-model="edit.Follow" />跟随来源变化</label
        >
        <label
          >集合首页<select v-model="edit.Home">
            <option value="">目录</option>
            <option v-for="p in d.Pages" :key="p.Source" :value="p.Source">
              {{ p.Title }}
            </option>
          </select></label
        >
        <button
          @click="
            doAction(
              'shareSettings',
              '确认当前成员和模式？将暂停自动同步，积压变化需复核。',
              { Follow: edit.Follow, Home: edit.Home, Note: edit.Note },
            )
          "
        >
          保存分享设置
        </button>
      </div>
    </section>
    <p v-if="tab === '链接保护' && !['live', 'held'].includes(d.Status)">
      链接已失效，无法复活。请从思源另建分享。
    </p>
    <section v-if="tab === '来源与同步'" class="panel">
      <h2>已送达的来源</h2>
      <p>
        只显示最后核对结果。暂停不会撤回阅读，明确失权仍执行。固定快照不自动更新。
      </p>
      <p v-if="!values(d.Scopes).length">
        从桌面插件完成第一次选稿后，可在这里管理根范围。
      </p>
      <div class="item" v-for="sc in values(d.Scopes)" :key="sc.Root">
        <strong>{{ sc.Root }} · {{ states[sc.Mode] }}</strong>
        <p>
          {{
            d.Pages.filter((p: Row) => p.Roots?.includes(sc.Root))
              .map((p: Row) => p.Title)
              .join("、")
          }}
        </p>
        <template v-if="d.Status === 'live' && (!isShare || d.Follow)"
          ><div class="fields">
            <label
              >负责人<select v-model="owners[sc.Root]">
                <option value="">未指定</option>
                <option
                  v-for="device in data!.Devices.filter(
                    (dev: Row) => dev.Status === 'active',
                  )"
                  :key="device.ID"
                  :value="device.ID"
                >
                  {{ device.Name }} · {{ short(device.ID) }}
                </option>
              </select></label
            >
            <label
              >更新方式<select v-model="modes[sc.Root]">
                <option value="manual">手动 / 暂停</option>
                <option value="members">自动更新成员</option>
                <option v-if="sc.Kind !== 'doc' && !d.Single" value="all">
                  自动纳入已核新稿
                </option>
              </select></label
            >
          </div>
          <button
            v-if="sc.Kind === 'doc' && !d.Single"
            @click="
              doAction(
                'expandScope',
                '将单篇扩展为同根子树？原自动任务会失效。保留已有成员，重建基准并切换为手动。既有子页、移入和恢复内容仍须逐篇确认。',
                { Root: sc.Root, Approved: true },
              )
            "
          >
            扩展为同根子树
          </button>
          <p v-if="modes[sc.Root] === 'all'">
            请先分别指定位置、草稿与私密限制观察者。在桌面「任务与同步」从此根新建同步稿。只有创建回执与保存内容均可核时才自动纳入。普通新增、移入和恢复仍须审阅。
          </p>
          <button @click="scope(sc.Root)">更新同步设置</button></template
        >
        <button
          v-if="!isShare"
          class="danger"
          @click="
            doAction('dropScope', '移除本根后，无其他覆盖的成员立即撤下。', {
              Root: sc.Root,
            })
          "
        >
          移除根
        </button>
      </div>
      <template v-if="!isShare"
        ><label>排除子树（根 ID，空格分隔）<input v-model="exclude" /></label
        ><button
          @click="
            doAction(
              'exclude',
              '排除项及后代将立即撤下，取消排除不自动复开。',
              { Sources: ids(exclude) },
            )
          "
        >
          保存排除项
        </button></template
      >
    </section>
  </template>
  <form class="editor" v-if="!d || tab === '站点设置'" @submit.prevent="save">
    <section class="panel form-stack">
      <h2>{{ d ? "基础设置" : "创建草拟站点" }}</h2>
      <div class="fields">
        <label
          >站点类型<select v-model="edit.Kind" :disabled="!!d">
            <option v-for="k in ['wiki', 'blog', 'manual']" :key="k" :value="k">
              {{ kinds[k] }}
            </option>
          </select></label
        ><label
          >站名<input required maxlength="50" v-model.trim="edit.Name"
        /></label>
      </div>
      <label>简介<textarea v-model="edit.Intro"></textarea></label>
      <div class="fields">
        <label>图标文字<input maxlength="4" v-model="edit.Icon" /></label
        ><label
          >配色<select v-model="edit.Color">
            <option value="pine">松绿</option>
            <option value="clay">陶红</option>
            <option value="ink">靛蓝</option>
          </select></label
        ><label>后台备注<input v-model="edit.Note" /></label>
      </div>
      <h3 class="subsection">访问入口与首页</h3>
      <label
        >访问入口<input
          v-model.trim="edit.URL"
          @input="challenge = undefined"
          type="url"
          :placeholder="data!.Settings.Base + '自动分配'"
      /></label>
      <p>
        留空自动分配。共域使用单段英文路径，独立域名须先配置 HTTPS，再验证访问。
      </p>
      <button
        v-if="edit.URL && !edit.URL.startsWith(data!.Settings.Base)"
        type="button"
        @click="
          act(
            { Action: 'domain', URL: edit.URL },
            '',
            false,
            (r) => (challenge = r),
          )
        "
      >
        生成域名验证
      </button>
      <a
        v-if="challenge"
        :href="challenge.Address"
        target="_blank"
        rel="noreferrer"
        >打开新入口，验证后返回保存 <Glyph name="external"
      /></a>
      <label v-if="d" class="check"
        ><input type="checkbox" v-model="edit.Keep" />保留本站旧址跳转</label
      ><label class="check"
        ><input
          type="checkbox"
          v-model="edit.Reuse"
        />允许使用已释放地址，原书签可能到达本站</label
      >
      <label v-if="d"
        >首页<select v-model="edit.Home">
          <option value="">默认目录或文章列表</option>
          <option v-for="p in d.Pages" :key="p.Source" :value="p.Source">
            {{ p.Title }}
          </option>
        </select></label
      >
      <h3 class="subsection">发现范围</h3>
      <PolicyFields :policy="edit.Policy" :blog="edit.Kind === 'blog'" />
    </section>
    <section class="comparison">
      <div class="saved" v-if="d">
        <h3>{{ d.Status === "live" ? "当前在线" : "当前已保存" }}</h3>
        <strong>{{ d.Name }}</strong>
        <p>{{ d.URL }}</p>
        <p>首页 · {{ homeTitle(d) }}<br />{{ policyText(d) }}</p>
      </div>
      <div
        class="sample"
        :class="{ clay: edit.Color === 'clay', ink: edit.Color === 'ink' }"
      >
        <small>读者入口预览 · 编辑草稿</small>
        <h2>
          <span>{{ edit.Icon || d?.Icon }}</span>{{ edit.Name || "未命名站点" }}
        </h2>
        <p v-if="edit.Intro">{{ edit.Intro }}</p>
        <p>{{ edit.URL || "保存后自动分配入口" }}</p>
        <p>首页 · {{ homeTitle(edit) }}<br />{{ policyText(edit) }}</p>
      </div>
      <p>
        {{
          d?.Status === "live"
            ? "保存后立即更新在线站点。"
            : "保存后不会开放，需核对内容并启用。"
        }}<span v-if="d && d.URL !== edit.URL">{{
          edit.Keep ? "原地址将跳转到新入口。" : "原地址将关闭。"
        }}</span>
      </p>
      <p v-if="d && ['bin', 'cleaning'].includes(d.Status)">
        此站点已移入回收站，无法保存更改。
      </p>
      <button v-else class="primary">
        {{ d ? "保存更改" : "保存草拟站点" }}
      </button>
    </section>
  </form>
</template>
