<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import QRCode from "qrcode";
import { CheckCircle2, Clock, LoaderCircle, RefreshCw, TriangleAlert, Wifi, XCircle } from "lucide-vue-next";
import { app, callAction, errText, pushLog, refreshInfo, toast } from "@/store/app";

const emit = defineEmits(["connected", "result"]);
const status = ref("starting"); // starting | waiting | connected | need_port | expired | error
const qrText = ref("");
const qrImage = ref("");
const serviceName = ref("");
const message = ref("");
const logLines = ref([]);
const remaining = ref(0);
const busy = ref(false);
let deadline = 0;
let pollTimer = null;
let countdownTimer = null;
let stopped = false;

const statusText = computed(() => {
  switch (status.value) {
    case "starting": return "正在生成二维码…";
    case "waiting": return "等待手机扫码…";
    case "connected": return "已连接";
    case "need_port": return "配对成功，需要连接端口";
    case "expired": return "二维码已过期";
    case "error": return "扫码配对失败";
    default: return "";
  }
});

function clearTimers() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
}

async function start() {
  clearTimers();
  stopped = false;
  busy.value = true;
  status.value = "starting";
  message.value = "";
  logLines.value = [];
  qrText.value = "";
  qrImage.value = "";
  try {
    const res = await callAction("qr-start", {});
    if (!res.ok) throw new Error(res.message || "生成二维码失败");
    qrText.value = res.qr_text;
    serviceName.value = res.service_name;
    remaining.value = res.expires_in || 180;
    deadline = Date.now() + remaining.value * 1000;
    qrImage.value = await QRCode.toDataURL(res.qr_text, {
      width: 520,
      margin: 2,
      errorCorrectionLevel: "M",
      color: { dark: "#0b0b0c", light: "#ffffff" },
    });
    status.value = "waiting";
    countdownTimer = setInterval(() => {
      remaining.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (remaining.value <= 0 && status.value === "waiting") {
        status.value = "expired";
        clearTimers();
      }
    }, 500);
    schedulePoll(500);
  } catch (err) {
    status.value = "error";
    message.value = errText(err);
  } finally {
    busy.value = false;
  }
}

function schedulePoll(delay = 700) {
  if (stopped) return;
  pollTimer = setTimeout(pollOnce, delay);
}

async function pollOnce() {
  if (stopped) return;
  if (Date.now() > deadline) {
    status.value = "expired";
    clearTimers();
    return;
  }
  try {
    const res = await callAction("qr-poll", {});
    (res.log || []).forEach((line) => {
      logLines.value.push(line);
      pushLog(line);
    });
    if (stopped) return;
    if (res.status === "waiting") {
      if (typeof res.expires_in === "number") remaining.value = res.expires_in;
      status.value = "waiting";
      schedulePoll();
      return;
    }
    if (res.status === "connected") {
      status.value = "connected";
      message.value = res.message || "扫码配对并连接成功";
      if (res.address) {
        app.serial = res.address;
        app.savedSerial = res.address;
        app.savedHost = res.address.includes(":") ? res.address.split(":")[0] : "";
      }
      clearTimers();
      await refreshInfo(false);
      toast("扫码配对并连接成功", "success");
      emit("connected", res);
      return;
    }
    if (res.status === "paired_no_connect") {
      status.value = "need_port";
      message.value = res.message || "已配对，但未发现连接端口";
      clearTimers();
      await refreshInfo(false);
      emit("result", res);
      return;
    }
    if (res.status === "expired" || res.status === "idle") {
      status.value = "expired";
      message.value = res.message || "二维码已过期，请刷新";
      clearTimers();
      return;
    }
    status.value = "error";
    message.value = res.message || "扫码配对失败";
    clearTimers();
  } catch (err) {
    if (stopped) return;
    status.value = "error";
    message.value = errText(err);
    clearTimers();
  }
}

onMounted(() => {
  start();
});

onBeforeUnmount(() => {
  stopped = true;
  clearTimers();
  callAction("qr-cancel", {}).catch(() => {});
});

defineExpose({ refresh: start });
</script>

<template>
  <div class="qr-panel">
    <div class="qr-layout">
      <div class="qr-frame">
        <template v-if="qrImage && (status === 'waiting' || status === 'starting')">
          <img :src="qrImage" alt="扫码配对二维码" class="qr-img" draggable="false" />
          <div class="qr-expire" :class="{ low: remaining <= 30 }">
            <Clock :size="12" /> 有效期 {{ Math.floor(remaining / 60) }}:{{ String(remaining % 60).padStart(2, "0") }}
          </div>
        </template>
        <div v-else class="qr-placeholder">
          <LoaderCircle v-if="status === 'starting'" :size="26" class="spin" />
          <CheckCircle2 v-else-if="status === 'connected'" :size="34" style="color: var(--st-ok)" />
          <TriangleAlert v-else-if="status === 'expired' || status === 'need_port'" :size="34" style="color: var(--st-warn)" />
          <XCircle v-else :size="34" style="color: var(--st-err)" />
        </div>
      </div>

      <div class="qr-info">
        <div class="qr-status">
          <LoaderCircle v-if="status === 'starting' || status === 'waiting'" :size="15" class="spin" />
          <CheckCircle2 v-else-if="status === 'connected'" :size="15" style="color: var(--st-ok)" />
          <TriangleAlert v-else-if="status === 'expired' || status === 'need_port'" :size="15" style="color: var(--st-warn)" />
          <XCircle v-else :size="15" style="color: var(--st-err)" />
          <span>{{ statusText }}</span>
        </div>

        <template v-if="status === 'waiting'">
          <p class="qr-steps">
            在平板打开：<b>设置 → 开发者选项 → 无线调试</b><br />
            点击 <b>“使用二维码配对设备”</b>，用平板摄像头扫描左侧二维码。<br />
            配对完成后会自动连接，无需再填写配对码和连接端口。<br />
            <span class="dim">如果平板一直转圈：请确认电脑防火墙允许 adb 局域网访问，或关闭二维码改用“配对码”方式（通常更稳定）。</span>
          </p>
          <div class="qr-meta">
            <span>服务名</span><code>{{ serviceName }}</code>
          </div>
        </template>
        <template v-else-if="status === 'connected'">
          <p class="qr-steps">已自动完成配对与连接，并保存为默认设备。</p>
          <div v-if="message" class="banner banner--ok"><CheckCircle2 :size="15" style="flex:none;margin-top:2px" /> {{ message }}</div>
        </template>
        <template v-else-if="status === 'need_port'">
          <p class="qr-steps">{{ message }}</p>
          <p class="qr-steps dim">手机已经信任这台电脑，不需要重新扫码；到“无线调试”主页面查看连接端口，用“连接无线设备…”填写 IP:端口 即可。</p>
        </template>
        <template v-else-if="status === 'expired'">
          <p class="qr-steps">{{ message || "二维码有效期已过（3 分钟），请刷新后让手机重新扫描。" }}</p>
        </template>
        <template v-else-if="status === 'error'">
          <p class="qr-steps">{{ message }}</p>
        </template>

        <div v-if="logLines.length" class="action-log log-box" style="max-height: 88px">
          <div v-for="(l, i) in logLines" :key="i">{{ l }}</div>
        </div>

        <div class="row-inline" style="margin-top: 4px">
          <button
            class="btn btn--ghost btn--sm"
            type="button"
            :disabled="busy || status === 'starting'"
            @click="start"
          >
            <RefreshCw :size="13" /> 刷新二维码
          </button>
          <span v-if="status === 'waiting'" class="dim" style="font-size: 11.5px">
            <Wifi :size="12" style="vertical-align: -2px" /> 正在监听配对服务广播
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.qr-panel { width: 100%; }
.qr-layout { display: flex; gap: 20px; align-items: stretch; flex-wrap: wrap; }
.qr-frame {
  flex: none; width: 284px; min-height: 284px; padding: 12px; border-radius: var(--radius-md);
  background: #ffffff; border: 1px solid var(--line); display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 8px;
}
.qr-img { width: 260px; height: 260px; image-rendering: pixelated; display: block; }
.qr-expire {
  display: inline-flex; align-items: center; gap: 4px; font-size: 11.5px; color: #5f5f66;
  font-variant-numeric: tabular-nums;
}
.qr-expire.low { color: #c98a00; }
.qr-placeholder {
  width: 260px; height: 260px; display: grid; place-items: center; color: #8b8b93;
}
.qr-info { flex: 1; min-width: 220px; display: flex; flex-direction: column; gap: 10px; }
.qr-status { display: flex; align-items: center; gap: 7px; font-size: 13.5px; font-weight: 600; }
.qr-steps { margin: 0; font-size: 12.5px; color: var(--text-2); line-height: 1.7; }
.qr-meta { display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: var(--text-3); }
.qr-meta code {
  font-family: var(--font-mono); font-size: 11px; color: var(--text-2);
  background: var(--bg-hover); padding: 2px 6px; border-radius: 5px; word-break: break-all;
}
</style>
