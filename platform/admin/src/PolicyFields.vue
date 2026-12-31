<script setup lang="ts">
import type { Row } from "./service";
const props = defineProps<{ policy: Row; blog: boolean; upper?: Row }>();
const labels: Record<string, string> = {
  Discover: "站内发现",
  Index: "外部收录",
  Feed: "RSS 订阅",
};
const enabled = (k: string) =>
  props.upper
    ? props.policy[k] !== "off" && props.upper[k] === "on"
    : props.policy[k] === "on";
</script>
<template>
  <div class="fields policy">
    <label
      v-for="key in blog
        ? ['Discover', 'Index', 'Feed']
        : ['Discover', 'Index']"
      :key="key"
      >{{ labels[key]
      }}<select v-model="policy[key]">
        <option v-if="upper" value="">继承站点</option>
        <option value="on">开启</option>
        <option value="off">关闭</option></select
      ><small>{{
        !enabled("Discover")
          ? "随站内发现关闭"
          : !enabled(key)
            ? upper?.[key] === "off"
              ? "受站点限制"
              : "本项已关闭"
            : "允许展示"
      }}</small></label
    >
  </div>
  <p class="scope-note">
    关闭发现会隐藏目录、搜索、反链、卡片、地图和订阅。已开放的文章和附件仍可通过直达链接访问。<span
      v-if="blog && enabled('Feed') && enabled('Discover')"
      >RSS 仍会分发标题和摘要，独立于收录。</span
    >
  </p>
</template>
