<script setup>
import { computed } from "vue";
import { motion } from "motion-v";
import {
  Cable, CheckCircle2, CircleSlash, LoaderCircle, Monitor, Play, Power,
  RefreshCw, RotateCcw, Square, Tablet, TriangleAlert, Wand2, Usb, Wifi,
} from "lucide-vue-next";
import Switch from "@/components/Switch.vue";
import {
  app, isRunning, mouseButtonLabels, profileSummary, refreshInfo,
  startBridge, stopBridge, setAutostart, statusMeta, toast, errText,
} from "@/store/app";
import { rowEnter } from "@/lib/motion";

const heroIcon = computed(() => {
  switch (app.bridgeState) {
    case "starting":
    case "reconnecting": return LoaderCircle;
    case "host": return Monitor;
    case "tablet": return Tablet;
    case "error": return TriangleAlert;
    default: return Power;
  }
});

const heroSub = computed(() => {
  const key = app.profile.toggle_key;
  const side = app.profile.toggle_mouse_button;
  const sideText = side === "none" ? "" : " 或 " + mouseButtonLabels[side];
  switch (app.bridgeState) {
    case "host":
      return `按 ${key}${sideText} 即可把键鼠交给平板`;
    case "tablet":
      return `平板正在接管键鼠，再按 ${key}${sideText} 回到电脑`;
    case "starting":
      return "正在连接平板并创建虚拟键鼠（UHID）…";
    case "reconnecting":
      return app.lastError
        ? `连接中断：${app.lastError} · 正在自动重连…`
        : "与平板的连接中断，正在自动重连…";
    case "error":
      return app.lastError || "桥接异常退出，请查看日志后重试";
    default:
      return "点击启动桥接；平时键鼠仍正常控制电脑，按切换键才交给平板";
  }
});

const deviceLabel = computed(() => {
  if (app.serial) return app.serial;
  if (app.savedSerial) return `自动（上次：${app.savedSerial}）`;
  return "自动检测";
});

const tailLogs = computed(() => app.logs.slice(-8));
const wiring = computed(() => ({
  clipboard: app.profile.clipboard,
  audio: app.profile.audio,
  mount: app.profile.mount,
}));

async function onRefresh() {
  try {
    await refreshInfo(false);
    toast("连接状态已刷新", "success");
  } catch (err) {
    toast(errText(err), "error");
  }
}
async function onRestart() {
  if (isRunning.value) await stopBridge();
  await startBridge();
}
</script>

<template>
  <div class="view">
    <div class="view-inner">
      <div class="view-head">
        <div>
          <h1>状态总览</h1>
          <p>把 Android 平板当作外接键鼠、剪贴板和音频目标</p>
        </div>
        <div class="actions">
          <button class="btn btn--ghost btn--sm" type="button" @click="onRefresh">
            <RefreshCw :size="13" /> 刷新连接
          </button>
          <button class="btn btn--ghost btn--sm" type="button" @click="app.view = 'wizard'">
            <Wand2 :size="13" /> 运行配置向导
          </button>
        </div>
      </div>

      <div v-if="app.bridgeWarning && app.bridgeState !== 'error'" class="banner banner--warn" style="margin-bottom: 12px">
        <TriangleAlert :size="15" style="margin-top: 2px; flex: none" />
        <div style="flex: 1">{{ app.bridgeWarning }}</div>
        <button class="btn btn--ghost btn--sm" type="button" @click="app.bridgeWarning = ''">知道了</button>
      </div>
      <div v-if="app.bridgeState === 'error'" class="banner banner--error" style="margin-bottom: 12px">
        <TriangleAlert :size="15" style="margin-top: 2px; flex: none" />
        <div>
          <b>桥接异常退出</b>
          <div style="margin-top: 2px">{{ app.lastError || "请打开日志查看详细原因" }}</div>
        </div>
      </div>

      <motion.div class="card hero" v-bind="rowEnter(0)">
        <div class="hero-top">
          <div class="hero-orb" :class="statusMeta.tone">
            <component :is="heroIcon" :size="22" :class="{ spin: app.bridgeState === 'starting' || app.bridgeState === 'reconnecting' }" />
          </div>
          <div style="min-width: 0">
            <h2>{{ statusMeta.label }}</h2>
            <div class="hero-sub">{{ heroSub }}</div>
          </div>
        </div>

        <div class="hero-actions">
          <button
            v-if="!isRunning"
            class="btn btn--solid btn--lg"
            type="button"
            :disabled="!!app.working"
            @click="startBridge"
          >
            <LoaderCircle v-if="app.working === 'start'" :size="15" class="spin" />
            <Play v-else :size="15" />
            启动桥接
          </button>
          <template v-else>
            <button class="btn btn--ghost btn--lg" type="button" :disabled="!!app.working" @click="stopBridge">
              <Square :size="14" /> 停止桥接
            </button>
            <button class="btn btn--ghost btn--lg" type="button" :disabled="!!app.working" @click="onRestart">
              <RotateCcw :size="14" /> 重启
            </button>
          </template>
          <button class="btn btn--ghost btn--lg" type="button" @click="app.view = 'connection'">
            <Cable :size="14" /> 管理连接
          </button>
        </div>

        <div class="hero-meta">
          <span class="chip" :class="{ blue: !!app.serial }">
            <Wifi v-if="app.serial && app.serial.includes(':')" :size="12" />
            <Usb v-else :size="12" />
            设备：{{ deviceLabel }}
          </span>
          <span class="chip" :class="{ green: wiring.clipboard }">
            <CheckCircle2 v-if="wiring.clipboard" :size="12" />
            <CircleSlash v-else :size="12" /> 剪贴板
          </span>
          <span class="chip" :class="{ green: wiring.audio }">音频 {{ wiring.audio ? "开" : "关" }}</span>
          <span class="chip" :class="{ green: wiring.mount }">挂载 {{ wiring.mount ? "开" : "关" }}</span>
          <span class="chip" :class="{ green: app.profile.tether }">网络共享 {{ app.profile.tether ? "开" : "关" }}</span>
          <span class="chip">切换键 {{ app.profile.toggle_key }}</span>
        </div>
      </motion.div>

      <div class="grid-2" style="margin-top: 12px">
        <motion.div class="card" v-bind="rowEnter(1)">
          <div class="row">
            <div class="row-main">
              <div class="row-title">ADB 连接</div>
              <div class="row-desc">
                <template v-if="app.devices.length">
                  <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px">
                    <span v-for="d in app.devices" :key="d.serial" class="chip" :class="d.wireless ? 'blue' : 'green'">
                      <Wifi v-if="d.wireless" :size="11" /><Usb v-else :size="11" />
                      {{ d.serial }}
                    </span>
                  </div>
                </template>
                <template v-else>{{ app.adbError || "当前没有已连接的 ADB 设备" }}</template>
              </div>
            </div>
          </div>
          <div class="row">
            <div class="row-main">
              <div class="row-title">记住的默认设备</div>
              <div class="row-desc mono">{{ app.savedSerial || "尚未连接过设备" }}</div>
            </div>
            <div class="row-side">
              <button class="btn btn--ghost btn--sm" type="button" @click="app.view = 'connection'">连接管理</button>
            </div>
          </div>
        </motion.div>

        <motion.div class="card" v-bind="rowEnter(2)">
          <div class="row">
            <div class="row-main">
              <div class="row-title">当前配置</div>
              <div class="row-desc" style="margin-top: 4px">{{ profileSummary().join("；") }}</div>
              <div class="row-desc" style="margin-top: 6px">
                侧键：{{ mouseButtonLabels[app.profile.toggle_mouse_button] }} · 鼠标速度 ×{{ Number(app.profile.mouse_scale).toFixed(2) }}
                <template v-if="app.profile.edge_monitor"> · 边缘穿越 {{ app.profile.edge_monitor }}</template>
              </div>
            </div>
            <div class="row-side">
              <button class="btn btn--ghost btn--sm" type="button" @click="app.view = 'features'">编辑</button>
            </div>
          </div>
          <div class="row">
            <div class="row-main">
              <div class="row-title">登录桌面时自动启动</div>
              <div class="row-desc">开机后自动在托盘后台运行，无需手动打开</div>
            </div>
            <div class="row-side">
              <Switch :model-value="app.autostart" @update:model-value="setAutostart" />
            </div>
          </div>
        </motion.div>
      </div>

      <div class="section-label">最近日志</div>
      <motion.div class="card" v-bind="rowEnter(3)">
        <div v-if="tailLogs.length" class="log-tail log-box">
          <div v-for="l in tailLogs" :key="l.id" :class="l.level && `log-line ${l.level}`">{{ l.text }}</div>
        </div>
        <div v-else class="empty">暂无日志，启动桥接后会在这里显示</div>
        <div class="row" style="padding: 9px 18px; border-top: 1px solid var(--line)">
          <span class="row-desc" style="margin: 0">日志会实时写入“日志”页，也保存在托盘后台进程中</span>
          <span style="flex: 1" />
          <button class="btn btn--sm" type="button" @click="app.view = 'logs'">查看全部</button>
        </div>
      </motion.div>
    </div>
  </div>
</template>
