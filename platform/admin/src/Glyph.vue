<script setup lang="ts">
const shapes: Record<string, string> = {
  概览: "M3 4h7v7H3zM14 4h7v4h-7zM3 15h7v5H3zM14 12h7v8h-7z",
  独立分享:
    "M10 14a4.5 4.5 0 0 0 6.4 0l3.2-3.2a4.5 4.5 0 0 0-6.4-6.4L11.6 6M14 10a4.5 4.5 0 0 0-6.4 0l-3.2 3.2a4.5 4.5 0 0 0 6.4 6.4l1.6-1.6",
  站点: "M3 4h18v16H3zM3 9h18M9 9v11",
  发布记录: "M3 5v5h5M3.5 10a9 9 0 1 1 1 7M12 7v5l3 2",
  同步与设备: "M10 17H3V4h15v5M8 17v3m-3 0h6m3-9h7v10h-7z",
  维护: "m12 3 8 3v6q0 5-8 9-8-4-8-9V6zM8 12l3 3 5-6",
  平台设置: "M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z",
  exit: "M10 4H4v16h6M9 12h12m-4-4 4 4-4 4",
  menu: "M3 6h18M3 12h18M3 18h18",
  close: "m6 6 12 12M6 18 18 6",
  refresh:
    "M20 4v6h-6M4 20v-6h6M4.5 9a8 8 0 0 1 15.3 1M19.5 15a8 8 0 0 1-15.3-1",
  next: "m9 6 6 6-6 6",
  back: "M20 12H4m6-6-6 6 6 6",
  copy: "M9 9h11v12H9zM15 6V3H4v12h2",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zm-2 5 6 6",
  lock: "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4M12 15v2",
  external: "M13 4h7v7M20 4 10 14M9 5H4v15h15v-5",
  check: "m4 12 5 5L20 6",
  page: "M5 3h9l5 5v13H5zM14 3v5h5M9 12h6M9 16h5",
  plus: "M12 4v16M4 12h16",
};
defineProps<{ name: string }>();
</script>
<template>
  <svg
    class="glyph"
    width="20"
    height="20"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="shapes[name]" />
  </svg>
</template>
