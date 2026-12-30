<script setup lang="ts">
import type { Row } from "./service";
const props = defineProps<{ policy: Row; blog: boolean; upper?: Row }>();
const labels: Record<string, string> = {
  Discover: "站内发现",
  Index: "外部收录",
  Feed: "RSS 订阅",
};
const enabled = (k: string) =>
  props.policy[k] !== "off" && (!props.upper || props.upper[k] === "on");
</script>
<template>
  <div class="fields">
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
          ? "发现关闭，派生展示关闭"
          : !enabled(key)
            ? upper?.[key] === "off"
              ? "受站点限制"
              : "本项已关闭"
            : "实际开启"
      }}</small></label
    >
  </div>
  <p>
    关闭发现会隐藏目录、搜索、反链、卡片、地图和订阅。文章直达和附件仍可访问。<span
      v-if="blog && enabled('Feed') && enabled('Discover')"
      >RSS 仍会分发标题和摘要，独立于收录。</span
    >
  </p>
</template>
