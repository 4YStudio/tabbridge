<script setup>
import { computed, onMounted, ref, watch } from "vue";
import {
  Cable, LayoutDashboard, ListChecks, Moon, MousePointerClick, Palette,
  ScrollText, SlidersHorizontal, Sun,
} from "lucide-vue-next";
import Segmented from "./Segmented.vue";
import { app, navBadgeClass, statusMeta, setTheme } from "@/store/app";
import { slideTo } from "@/lib/motion";

const items = [
  { view: "home", label: "状态总览", icon: LayoutDashboard },
  { view: "wizard", label: "配置向导", icon: ListChecks },
  { view: "connection", label: "连接", icon: Cable },
  { view: "features", label: "场景与功能", icon: SlidersHorizontal },
  { view: "switching", label: "切换与鼠标", icon: MousePointerClick },
  { view: "logs", label: "日志", icon: ScrollText },
];

const ROW = 38;
const navIndex = computed(() => items.findIndex((i) => i.view === app.view));
const navThumb = ref(null);
onMounted(() => {
  if (navThumb.value) navThumb.value.style.transform = `translateY(${navIndex.value * ROW}px)`;
});
watch(navIndex, (next, prev) => {
  slideTo(navThumb.value, `translateY(${Math.max(0, prev) * ROW}px)`, `translateY(${Math.max(0, next) * ROW}px)`);
});

const themeOptions = [
  { value: "light", label: "浅色", icon: Sun },
  { value: "system", label: "跟随", icon: Palette },
  { value: "dark", label: "深色", icon: Moon },
];
</script>

<template>
  <aside class="side">
    <div class="side-top" data-tauri-drag-region="deep">
      <div class="side-brand">
        <img src="/icon.png" alt="" draggable="false" />
        <span class="name">TabBridge</span>
        <span class="sub">Android 外设桥接</span>
      </div>
    </div>

    <nav class="side-nav">
      <span ref="navThumb" class="nav-thumb" :style="{ opacity: navIndex >= 0 ? 1 : 0 }" />
      <button
        v-for="item in items"
        :key="item.view"
        type="button"
        class="nav-item"
        :class="{ active: app.view === item.view }"
        @click="app.view = item.view"
      >
        <component :is="item.icon" :size="16" :stroke-width="1.8" />
        <span>{{ item.label }}</span>
        <span v-if="item.view === 'home'" class="badge" :class="navBadgeClass" />
      </button>
    </nav>

    <div class="side-foot">
      <div class="pill" :class="statusMeta.tone === 'idle' ? '' : statusMeta.tone" style="align-self: flex-start">
        <span class="dot" />
        <span>{{ statusMeta.label }}</span>
      </div>
      <Segmented
        :model-value="app.themeMode"
        :options="themeOptions"
        fill
        @update:model-value="setTheme"
      />
      <div class="ver">
        <span>TabBridge v{{ app.version || "–" }}</span>
      </div>
      <div class="tip">关闭窗口后会隐藏到系统托盘继续运行，右键托盘图标选择“退出”可完全停止。</div>
    </div>
  </aside>
</template>
