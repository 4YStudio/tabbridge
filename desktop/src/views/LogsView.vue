<script setup>
import { nextTick, onMounted, ref, watch } from "vue";
import { Check, Copy, FileText, FolderOpen, History, ScrollText, Trash2 } from "lucide-vue-next";
import Switch from "@/components/Switch.vue";
import ViewHeader from "@/components/ViewHeader.vue";
import { app, clearLogs, getLogPath, loadLogHistory, openLogDir, toast } from "@/store/app";

const panel = ref(null);
const autoscroll = ref(true);
const copied = ref(false);
const logFile = ref("");
const logDir = ref("");

onMounted(async () => {
  const info = await getLogPath();
  logFile.value = info.file || "";
  logDir.value = info.dir || "";
});

function scrollBottom() {
  if (!autoscroll.value || !panel.value) return;
  panel.value.scrollTop = panel.value.scrollHeight;
}
watch(
  () => app.logs.length,
  async () => {
    await nextTick();
    scrollBottom();
  },
);

async function copyAll() {
  const text = app.logs.map((l) => l.text).join("\n");
  try {
    await navigator.clipboard.writeText(text);
    copied.value = true;
    toast("日志已复制到剪贴板", "success");
    window.setTimeout(() => (copied.value = false), 1400);
  } catch {
    toast("复制失败：剪贴板不可用", "error");
  }
}
function clearAll() {
  clearLogs();
  toast("日志已清空（仅清空当前界面，全局日志文件保留）", "success");
}

const copiedPath = ref(false);
async function copyPath() {
  if (!logFile.value) return;
  try {
    await navigator.clipboard.writeText(logFile.value);
    copiedPath.value = true;
    toast("日志文件路径已复制", "success");
    window.setTimeout(() => (copiedPath.value = false), 1400);
  } catch {
    toast("复制失败：剪贴板不可用", "error");
  }
}
</script>

<template>
  <div class="view" style="display: flex; flex-direction: column; overflow: hidden; padding-bottom: 20px">
    <div class="view-inner" style="width: 100%; display: flex; flex-direction: column; flex: 1; min-height: 0">
      <ViewHeader title="日志" subtitle="桥接子进程的实时输出（stdout / stderr）">
        <button class="btn btn--ghost btn--sm" type="button" @click="copyAll">
          <Check v-if="copied" :size="13" /><Copy v-else :size="13" /> 复制
        </button>
        <button class="btn btn--ghost btn--sm btn--danger" type="button" @click="clearAll">
          <Trash2 :size="13" /> 清空
        </button>
      </ViewHeader>
      <div class="card card-pad" style="margin-bottom: 12px; padding: 12px 16px; display: flex; flex-direction: column; gap: 8px">
        <div class="row-inline" style="justify-content: space-between">
          <div class="row-inline" style="gap: 8px; min-width: 0">
            <FileText :size="15" class="muted" />
            <div style="min-width: 0">
              <div style="font-size: 12.5px; font-weight: 560">全局日志文件</div>
              <div class="mono dim" style="font-size: 11px; word-break: break-all">{{ logFile || "…" }}</div>
            </div>
          </div>
          <div class="row-inline">
            <button class="btn btn--ghost btn--sm" type="button" @click="loadLogHistory(400)">
              <History :size="13" /> 载入历史日志
            </button>
            <button class="btn btn--ghost btn--sm" type="button" @click="copyPath">
              <Check v-if="copiedPath" :size="13" /><Copy v-else :size="13" /> 复制路径
            </button>
            <button class="btn btn--ghost btn--sm" type="button" @click="openLogDir">
              <FolderOpen :size="13" /> 打开日志目录
            </button>
          </div>
        </div>
        <div class="dim" style="font-size: 11.5px; line-height: 1.55">
          托盘、桥接子进程、API 调用、连接/配对操作、状态切换与自动重连、桌面通知、异常与崩溃信息都会写入该文件（单个 2MB 自动轮转，保留 5 个历史文件），
          重启软件或退出后仍保留，便于事后排查。
        </div>
      </div>
      <div class="row-inline" style="justify-content: space-between; margin-bottom: 10px">
        <span class="row-desc" style="margin: 0">{{ app.logs.length }} 行 · 最新输出在底部</span>
        <label class="row-inline" style="cursor: pointer; gap: 8px; font-size: 12px; color: var(--text-2)">
          自动滚动到底部
          <Switch v-model="autoscroll" />
        </label>
      </div>
      <div ref="panel" class="logs-panel log-box">
        <div v-if="!app.logs.length" class="empty">
          <ScrollText :size="20" style="margin-bottom: 6px; opacity: 0.5" />
          <div>暂无日志，启动桥接后会实时显示在这里</div>
        </div>
        <div
          v-for="l in app.logs"
          :key="l.id"
          class="log-line"
          :class="[l.level, { dim: l.fromFile }]"
          :style="l.fromFile ? 'opacity:.75' : ''"
        >{{ l.text }}</div>
      </div>
    </div>
  </div>
</template>
