<script setup lang="ts">
import { ref, reactive } from "vue";
import { post, refresh, run, busy, recovery, notice, error } from "./service";
const mode = ref("login"),
  proof = ref(""),
  password = ref(""),
  noBackup = ref(false),
  verified = ref(false);
const config = reactive({ Name: "我的灯台", Zone: "Asia/Shanghai", Base: "" });
function submit(draft = false) {
  run(async () => {
    const action =
      mode.value === "claim" && !verified.value
        ? "resume"
        : draft
          ? "draft"
          : mode.value;
    const res = await post(
      {
        Action: action,
        Proof: proof.value,
        Password: password.value,
        Name: config.Name,
        Zone: config.Zone,
      },
      true,
    );
    if (action === "resume") {
      verified.value = true;
      config.Base = res.Base;
      noBackup.value = res.BackupMode === "disabled";
      if (res.Draft) {
        config.Name = res.Draft.Name;
        config.Zone = res.Draft.Zone;
      }
      return;
    }
    if (draft) {
      notice.value = "已保存未生效的设置，下次用同一认领证明继续。";
      return;
    }
    if (res.Recovery) recovery.value = res.Recovery;
    proof.value = password.value = "";
    await refresh();
  });
}
function switchMode(m: string) {
  mode.value = m;
  verified.value = false;
  proof.value = password.value = error.value = notice.value = "";
}
</script>
<template>
  <main class="login">
    <section>
      <div class="logo"><i>灯</i>灯台</div>
      <p class="eyebrow">个人发布平台</p>
      <h1>
        {{
          mode === "claim"
            ? "认领平台"
            : mode === "recover"
              ? "找回管理权"
              : "登录管理后台"
        }}
      </h1>
      <form @submit.prevent="submit()">
        <label v-if="mode !== 'login'"
          >{{ mode === "claim" ? "部署时生成的认领证明" : "一次性恢复证明"
          }}<input
            required
            type="password"
            autocomplete="off"
            v-model.trim="proof"
        /></label>
        <template v-if="verified"
          ><label>平台名称<input required v-model.trim="config.Name" /></label
          ><label>时区<input required v-model.trim="config.Zone" /></label>
          <p>
            管理与分享入口 {{ config.Base
            }}<br />本机地址仅供本地验证，尚未确认外部可达。
          </p>
          <p v-if="noBackup" class="warning" role="alert">
            此安装已停用备份。磁盘损坏无法恢复数据。管理身份恢复证明只能找回登录权限。
          </p>
          <button type="button" @click="submit(true)">
            保存进度
          </button></template
        >
        <p v-if="mode === 'recover'">
          找回后将退出全部管理会话、暂停设备发布并更换恢复证明。已有读者权限保持不变。
        </p>
        <label v-if="mode !== 'claim' || verified"
          >{{ mode === "login" ? "登录口令" : "新登录口令，至少 12 个字符"
          }}<input
            type="password"
            required
            minlength="12"
            :autocomplete="
              mode === 'login' ? 'current-password' : 'new-password'
            "
            v-model="password"
        /></label>
        <button class="primary" :disabled="busy">
          {{
            busy
              ? "正在验证…"
              : mode === "claim"
                ? verified
                  ? "确认认领"
                  : "核验部署资格"
                : mode === "recover"
                  ? "确认找回并暂停设备"
                  : "登录"
          }}
        </button>
      </form>
      <div class="actions">
        <button
          v-for="m in ['login', 'claim', 'recover'].filter((v) => v !== mode)"
          :key="m"
          class="link"
          @click="switchMode(m)"
        >
          {{
            m === "login"
              ? "返回登录"
              : m === "claim"
                ? "首次认领"
                : "找回管理权"
          }}
        </button>
      </div>
    </section>
    <div class="poster" aria-hidden="true">
      <div class="beacon"></div>
      <p>在思源写作<br />让读者随时翻阅</p>
    </div>
  </main>
</template>
