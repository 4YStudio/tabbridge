<script setup>
import { onBeforeUnmount, onMounted, ref, computed } from "vue";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Copy, Minus, Square, X } from "lucide-vue-next";
import { app } from "@/store/app";

const win = getCurrentWindow();
const maximized = ref(false);
let unlisten;

const VIEW_TITLES = {
  home: ["状态总览", "TabBridge"],
  wizard: ["配置向导", "分步完成连接与启动"],
  connection: ["连接", "ADB 设备与无线调试"],
  features: ["场景与功能", "剪贴板 · 音频 · 存储挂载"],
  switching: ["切换与鼠标", "切换键 · 侧键 · 边缘穿越"],
  logs: ["日志", "桥接实时输出"],
};
const title = computed(() => (VIEW_TITLES[app.view] || VIEW_TITLES.home)[0]);
const sub = computed(() => (VIEW_TITLES[app.view] || VIEW_TITLES.home)[1]);

async function syncMaximized() {
  try {
    maximized.value = await win.isMaximized();
  } catch {}
}
async function minimize() {
  try { await win.minimize(); } catch {}
}
async function toggleMax() {
  try { await win.toggleMaximize(); } catch {}
  await syncMaximized();
}
async function close() {
  try { await win.close(); } catch {}
}
onMounted(async () => {
  await syncMaximized();
  try { unlisten = await win.onResized(() => void syncMaximized()); } catch {}
});
onBeforeUnmount(() => { unlisten?.(); unlisten = undefined; });
</script>

<template>
  <header class="titlebar" data-tauri-drag-region="deep" @dblclick="toggleMax">
    <span class="tb-title" data-tauri-drag-region="deep">{{ title }}</span>
    <span class="tb-sub" data-tauri-drag-region="deep">{{ sub }}</span>
    <div class="spacer" data-tauri-drag-region="deep" />
    <div class="wbtns">
      <button class="wbtn" type="button" title="最小化" @click="minimize">
        <Minus :size="14" :stroke-width="1.7" />
      </button>
      <button class="wbtn" type="button" :title="maximized ? '还原' : '最大化'" @click="toggleMax">
        <Copy v-if="maximized" :size="12" :stroke-width="1.7" />
        <Square v-else :size="12" :stroke-width="1.7" />
      </button>
      <button class="wbtn wbtn--close" type="button" title="关闭（隐藏到托盘）" @click="close">
        <X :size="14" :stroke-width="1.7" />
      </button>
    </div>
  </header>
</template>
