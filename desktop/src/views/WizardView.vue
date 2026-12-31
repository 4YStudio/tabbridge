<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { motion } from "motion-v";
import {
  ArrowLeft, ArrowRight, Briefcase, Cable, Check, CheckCircle2, CircleAlert,
  LoaderCircle, MonitorPlay, MousePointerClick, PenLine, Play, RefreshCw, Router,
  QrCode, Smartphone, Sparkles, Usb, Wifi, XCircle, Zap,
} from "lucide-vue-next";
import QrPairPanel from "@/components/QrPairPanel.vue";
import Segmented from "@/components/Segmented.vue";
import Switch from "@/components/Switch.vue";
import {
  PRESETS, app, applyPreset, discoverServices, errText, mouseButtonLabels,
  profileSummary, refreshInfo, runConnectionAction, saveConfig, startBridge, toast,
} from "@/store/app";
import { rowEnter } from "@/lib/motion";

const P_ICONS = { daily: Sparkles, office: Briefcase, media: MonitorPlay, light: Zap };
const methods = [
  { value: "auto", label: "自动 / 当前设备", icon: Zap },
  { value: "pair", label: "配对码", icon: Smartphone },
  { value: "qr", label: "扫码配对", icon: QrCode },
  { value: "connect", label: "连接无线", icon: Wifi },
  { value: "wifi", label: "USB → 无线", icon: Usb },
];

const pairingServices = computed(() => app.services.filter((s) => s.type === "pairing"));
const pairDiscoveredText = computed(() => {
  const svc = pairingServices.value[0];
  return svc ? `已自动发现配对服务：${svc.address}（${svc.instance}）` : "";
});
let pairPollTimer = null;
let pairPolling = false;
const pairManual = ref(false);
const pairSelectedInstance = ref("");

function stopPairPoll() {
  if (pairPollTimer) { clearInterval(pairPollTimer); pairPollTimer = null; }
}
function startPairPoll() {
  stopPairPoll();
  if (app.wizard.method !== "pair" || pairManual.value) return;
  pollPairing();
  pairPollTimer = setInterval(pollPairing, 1500);
}

async function pollPairing() {
  if (app.wizard.method !== "pair" || pairManual.value || pairPolling) return;
  pairPolling = true;
  try {
    await discoverServices();
    if (!pairManual.value && app.wizard.method === "pair") {
      const list = app.services.filter((s) => s.type === "pairing");
      if (!list.length) return;
      const svc = list.find((s) => s.instance === pairSelectedInstance.value) || list[0];
      pairSelectedInstance.value = svc.instance;
      app.wizard.pair.ip = svc.ip;
      app.wizard.pair.pair_port = String(svc.port);
    }
  } finally {
    pairPolling = false;
  }
}

watch(
  () => app.wizard.method,
  (method) => {
    if (method === "pair") startPairPoll();
    else stopPairPoll();
  },
);
watch(pairManual, (manual) => {
  if (app.wizard.method !== "pair") return;
  if (manual) stopPairPoll();
  else startPairPoll();
});
onBeforeUnmount(stopPairPoll);

function onQrConnected(res) {
  app.wizard.result = {
    ok: true,
    message: res.message || "扫码配对并连接成功",
    address: res.address || "",
    log: res.log || [],
  };
  app.wizard.resultOk = true;
  app.savedSerial = res.address || app.serial;
  app.serial = res.address || app.serial;
  if (res.address) app.wizard.connect.address = res.address;
}
function onQrResult(res) {
  app.wizard.result = {
    ok: false,
    message: res.message || "已配对，但需要连接端口",
    address: "",
    log: res.log || [],
  };
  app.wizard.resultOk = false;
}

const usbDevices = computed(() => app.devices.filter((d) => !d.wireless).map((d) => d.serial));
const pairingHosts = computed(() => {
  const set = new Set();
  (app.mdns.pairing || []).forEach((a) => set.add(a.split(":")[0]));
  if (app.usbIp) set.add(app.usbIp);
  if (app.savedHost) set.add(app.savedHost);
  return [...set];
});
const connectCandidates = computed(() => {
  const list = [...(app.mdns.connecting || [])];
  if (app.savedSerial && app.savedSerial.includes(":") && !list.includes(app.savedSerial)) list.push(app.savedSerial);
  return list;
});

const pairPortPlaceholder = computed(() => {
  const ip = app.wizard.pair.ip.trim();
  const match = (app.mdns.pairing || []).find((a) => a.split(":")[0] === ip);
  if (match) return `自动发现：${match.split(":")[1]}`;
  return "平板弹窗里的配对端口";
});

async function doRefresh() {
  try { await refreshInfo(false); toast("已刷新连接状态", "success"); }
  catch (err) { toast(errText(err), "error"); }
}

async function runAction(action, payload) {
  app.wizard.busy = true;
  app.wizard.result = null;
  const res = await runConnectionAction(action, payload);
  app.wizard.result = res;
  app.wizard.resultOk = res.ok;
  app.wizard.busy = false;
  if (res.ok && res.address) {
    app.wizard.connect.address = res.address;
  }
}

function doPair() {
  const payload = pairManual.value
    ? { ...app.wizard.pair }
    : {
        ip: app.wizard.pair.ip,
        pair_port: app.wizard.pair.pair_port,
        code: app.wizard.pair.code,
        connect_port: app.wizard.pair.connect_port,
      };
  runAction("pair", payload);
}
function doConnect() {
  runAction("connect", { address: app.wizard.connect.address.trim() });
}
function doWifi() {
  runAction("wifi", {
    serial: app.wizard.wifi.serial || usbDevices.value[0] || "",
    port: Number(app.wizard.wifi.port) || 5555,
  });
}

function markCustom() {
  app.wizard.custom = true;
  app.wizard.preset = "";
}

const presetTitle = computed(() => {
  const p = PRESETS.find((x) => x.key === app.wizard.preset);
  return p ? p.title : "自定义配置";
});

const deviceSummary = computed(() => {
  if (app.serial) return app.serial;
  if (app.savedSerial) return `自动（上次：${app.savedSerial}）`;
  return "自动（当前唯一设备 / 自动重连）";
});

async function finish(start) {
  app.wizard.busy = true;
  try {
    await saveConfig(false);
    if (start) {
      await startBridge();
      app.view = "home";
    } else {
      toast("配置已保存", "success");
      app.view = "home";
    }
  } catch (err) {
    toast(errText(err), "error", 6000);
  } finally {
    app.wizard.busy = false;
  }
}
</script>

<template>
  <div class="view">
    <div class="view-inner">
      <div class="view-head">
        <div>
          <h1>配置向导</h1>
          <p>像终端向导一样一步一步连接平板、选择场景并启动桥接</p>
        </div>
        <div class="actions">
          <span class="pill" :class="app.wizard.step === 3 ? 'ok' : ''">第 {{ app.wizard.step }} / 3 步</span>
        </div>
      </div>

      <div class="steps">
        <div class="step" :class="{ active: app.wizard.step === 1, done: app.wizard.step > 1 }">
          <span class="n"><Check v-if="app.wizard.step > 1" :size="13" /><template v-else>1</template></span>
          连接设备
        </div>
        <span class="step-line" />
        <div class="step" :class="{ active: app.wizard.step === 2, done: app.wizard.step > 2 }">
          <span class="n"><Check v-if="app.wizard.step > 2" :size="13" /><template v-else>2</template></span>
          使用场景
        </div>
        <span class="step-line" />
        <div class="step" :class="{ active: app.wizard.step === 3 }">
          <span class="n">3</span>
          确认启动
        </div>
      </div>

      <div class="wizard-body">
        <!-- Step 1 -->
        <motion.div v-if="app.wizard.step === 1" key="s1" v-bind="rowEnter(0)">
          <div class="card card-pad">
            <div style="display: flex; align-items: center; gap: 10px; margin-bottom: 12px">
              <Segmented v-model="app.wizard.method" :options="methods" fill />
              <button class="icon-btn" type="button" title="刷新连接状态" @click="doRefresh">
                <RefreshCw :size="14" />
              </button>
            </div>

            <!-- auto -->
            <div v-if="app.wizard.method === 'auto'">
              <div class="field">
                <label>目标设备（留空 = 自动选择 / 自动重连记住的无线设备）</label>
                <div class="row-inline">
                  <input
                    v-model="app.serial"
                    class="input input--mono"
                    style="flex: 1; min-width: 220px"
                    list="tb-devices"
                    :placeholder="app.savedSerial ? `自动（上次：${app.savedSerial}）` : '自动检测当前已连接设备'"
                  />
                  <datalist id="tb-devices">
                    <option v-for="d in app.devices" :key="d.serial" :value="d.serial" />
                  </datalist>
                  <button class="btn btn--ghost btn--sm" type="button" @click="app.serial = ''">清空</button>
                </div>
                <span class="hint">同一 IP 无线调试端口变化时会尝试 mDNS 自动发现新端口。</span>
              </div>
              <div v-if="app.devices.length" style="margin-top: 14px">
                <div class="section-label" style="margin: 0 0 6px">当前已连接（点击选用；USB 有线比无线更稳）</div>
                <div class="row-inline">
                  <button
                    v-for="d in app.devices"
                    :key="d.serial"
                    type="button"
                    class="chip"
                    :class="[d.wireless ? 'blue' : 'green', { 'chip--on': app.serial === d.serial }]"
                    style="cursor: pointer; height: 26px"
                    @click="app.serial = d.serial"
                  >
                    <Wifi v-if="d.wireless" :size="12" /><Usb v-else :size="12" />
                    {{ d.serial }} · {{ d.wireless ? "无线" : "USB 有线" }}
                  </button>
                </div>
              </div>
              <div v-if="!app.devices.some((d) => !d.wireless) && app.usbAdbInterfaces.length" class="banner banner--warn" style="margin-top: 12px">
                <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  检测到 USB 设备 {{ app.usbAdbInterfaces[0].product || app.usbAdbInterfaces[0].serial }}，但 ADB 尚未识别它；
                  请到“连接”页点击“重新识别 USB”。
                </div>
              </div>
              <div v-if="app.pendingDevices.length" class="banner banner--warn" style="margin-top: 12px">
                <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  检测到未就绪设备：
                  <span v-for="p in app.pendingDevices" :key="p.serial" class="mono">{{ p.serial }}（{{ p.state }}） </span>
                  — USB 请在平板上点“允许 USB 调试”后刷新状态。
                </div>
              </div>
              <div v-else class="banner banner--warn" style="margin-top: 12px">
                <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  {{ app.adbError || "当前没有已连接的 ADB 设备" }}。可以切到“无线配对”或“USB → 无线”，也可以插上 USB 线后点右上角刷新。
                </div>
              </div>
              <div v-if="connectCandidates.length" style="margin-top: 12px">
                <div class="section-label" style="margin: 0 0 6px">mDNS 发现的已配对无线服务</div>
                <div class="row-inline">
                  <button
                    v-for="a in connectCandidates"
                    :key="a"
                    type="button"
                    class="chip blue"
                    style="cursor: pointer; height: 26px"
                    @click="app.serial = a"
                  >{{ a }}</button>
                </div>
              </div>
            </div>

            <!-- pair -->
            <div v-else-if="app.wizard.method === 'pair'" style="display: flex; flex-direction: column; gap: 12px">
              <div class="banner banner--info">
                <Smartphone :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  平板打开：<b>设置 → 开发者选项 → 无线调试 → 使用配对码配对设备</b>（保持弹窗打开）。
                  IP、配对端口和连接端口会自动发现，通常只需要输入 <b>6 位配对码</b>。
                </div>
              </div>

              <div class="pair-detect" :class="{ ok: !pairManual && pairDiscoveredText }">
                <PenLine v-if="pairManual" :size="15" />
                <LoaderCircle v-else-if="!pairDiscoveredText" :size="15" class="spin" />
                <Wifi v-else :size="15" />
                <div>
                  <div style="font-weight: 550">
                    {{ pairManual ? "手动填写模式" : (pairDiscoveredText || "正在自动发现配对服务…") }}
                  </div>
                  <div class="dim" style="font-size: 12px; margin-top: 2px">
                    <template v-if="pairManual">已停止自动发现。请填写平板配对弹窗里显示的 IP、配对端口和 6 位配对码（连接端口可留空）。</template>
                    <template v-else-if="pairDiscoveredText">平板弹窗打开期间会自动出现；下面已自动填好 IP 和端口</template>
                    <template v-else>请确认平板和电脑在同一局域网，且平板配对弹窗已打开</template>
                  </div>
                </div>
              </div>

              <div class="field" style="max-width: 320px">
                <label>配对码（6 位数字）</label>
                <input
                  v-model="app.wizard.pair.code"
                  class="input input--mono qr-code-input"
                  maxlength="12"
                  placeholder="123456"
                  autocomplete="off"
                />
              </div>

              <div class="row-inline" style="gap: 10px">
                <button class="btn btn--solid" type="button" :disabled="app.wizard.busy" @click="doPair">
                  <LoaderCircle v-if="app.wizard.busy" :size="14" class="spin" /><Wifi v-else :size="14" />
                  配对并连接
                </button>
                <label class="row-inline" style="font-size: 12px; color: var(--text-2); cursor: pointer; gap: 6px">
                  <input v-model="pairManual" type="checkbox" style="accent-color: var(--fill)" />
                  手动填写 IP / 端口（mDNS 不可用时）
                </label>
              </div>

              <div v-if="pairManual" class="grid-2" style="gap: 10px">
                <div class="field">
                  <label>平板 IP</label>
                  <input v-model="app.wizard.pair.ip" class="input input--mono" list="tb-pair-hosts" placeholder="192.168.x.x" />
                  <datalist id="tb-pair-hosts">
                    <option v-for="h in pairingHosts" :key="h" :value="h" />
                  </datalist>
                </div>
                <div class="field">
                  <label>配对端口</label>
                  <input v-model="app.wizard.pair.pair_port" class="input input--mono" :placeholder="pairPortPlaceholder" />
                </div>
                <div class="field">
                  <label>连接端口（可选，留空自动发现）</label>
                  <input v-model="app.wizard.pair.connect_port" class="input input--mono" placeholder="留空 = 自动发现" />
                </div>
              </div>
              <div v-else-if="!pairManual && app.wizard.pair.ip" class="row-inline" style="font-size: 12px; color: var(--text-2)">
                <span class="chip blue">IP {{ app.wizard.pair.ip }}</span>
                <span class="chip blue">配对端口 {{ app.wizard.pair.pair_port || "自动" }}</span>
                <span class="chip">连接端口：配对成功后自动查找</span>
              </div>
            </div>

            <!-- qr -->
            <div v-else-if="app.wizard.method === 'qr'">
              <QrPairPanel @connected="onQrConnected" @result="onQrResult" />
            </div>

            <!-- connect -->
            <div v-else-if="app.wizard.method === 'connect'" style="display: flex; flex-direction: column; gap: 10px">
              <div class="field">
                <label>无线调试地址（IP:端口）</label>
                <div class="row-inline">
                  <input
                    v-model="app.wizard.connect.address"
                    class="input input--mono"
                    style="flex: 1; min-width: 230px"
                    list="tb-connect-addrs"
                    placeholder="例如 192.168.1.20:37001"
                  />
                  <datalist id="tb-connect-addrs">
                    <option v-for="a in connectCandidates" :key="a" :value="a" />
                  </datalist>
                  <button class="btn btn--ghost btn--sm" type="button" @click="doRefresh"><RefreshCw :size="13" /> 重新发现</button>
                </div>
                <span class="hint">填写平板“无线调试”主页面显示的“IP 地址和端口”。只填 IP 时也会尝试用 mDNS 找端口。</span>
              </div>
              <div v-if="connectCandidates.length" class="row-inline">
                <button v-for="a in connectCandidates" :key="a" type="button" class="chip blue" style="cursor: pointer; height: 26px; border: 0" @click="app.wizard.connect.address = a">{{ a }}</button>
              </div>
              <div class="row-inline">
                <button class="btn btn--solid" type="button" :disabled="app.wizard.busy" @click="doConnect">
                  <LoaderCircle v-if="app.wizard.busy" :size="14" class="spin" /><Router v-else :size="14" />
                  连接并保存
                </button>
              </div>
            </div>

            <!-- wifi -->
            <div v-else style="display: flex; flex-direction: column; gap: 10px">
              <div class="banner banner--warn">
                <Usb :size="15" style="flex: none; margin-top: 2px" />
                <div>需要先用 USB 线连接平板并允许 USB 调试。切换成功后会读取平板 Wi-Fi IP、保存无线地址，之后可以拔掉 USB 线。部分新 Android 不支持 adb tcpip，请改用无线配对。</div>
              </div>
              <div class="grid-2" style="gap: 10px">
                <div class="field">
                  <label>USB 设备</label>
                  <select v-model="app.wizard.wifi.serial" class="select" :disabled="!usbDevices.length">
                    <option v-for="s in usbDevices" :key="s" :value="s">{{ s }}</option>
                  </select>
                  <span v-if="!usbDevices.length" class="hint">未发现 USB ADB 设备</span>
                </div>
                <div class="field">
                  <label>TCP 端口</label>
                  <input v-model.number="app.wizard.wifi.port" class="input input--mono" type="number" min="1024" max="65535" />
                </div>
              </div>
              <div class="row-inline">
                <button class="btn btn--solid" type="button" :disabled="app.wizard.busy || !usbDevices.length" @click="doWifi">
                  <LoaderCircle v-if="app.wizard.busy" :size="14" class="spin" /><Cable v-else :size="14" />
                  切换并保存无线地址
                </button>
              </div>
            </div>

            <div v-if="app.wizard.result" style="margin-top: 14px">
              <div class="banner" :class="app.wizard.resultOk ? 'banner--ok' : 'banner--error'">
                <CheckCircle2 v-if="app.wizard.resultOk" :size="15" style="flex: none; margin-top: 2px" />
                <XCircle v-else :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  <div style="font-weight: 550">{{ app.wizard.result.message }}</div>
                  <div v-if="app.wizard.result.address" class="mono" style="margin-top: 3px">{{ app.wizard.result.address }}</div>
                </div>
              </div>
              <div v-if="app.wizard.result.log?.length" class="action-log log-box">
                <div v-for="(l, i) in app.wizard.result.log" :key="i">{{ l }}</div>
              </div>
            </div>
          </div>
        </motion.div>

        <!-- Step 2 -->
        <motion.div v-else-if="app.wizard.step === 2" key="s2" v-bind="rowEnter(0)">
          <div class="preset-grid">
            <button
              v-for="p in PRESETS"
              :key="p.key"
              type="button"
              class="preset-card"
              :class="{ active: app.wizard.preset === p.key }"
              @click="applyPreset(p.key); app.wizard.custom = false"
            >
              <span class="pt">
                <component :is="P_ICONS[p.key]" :size="15" :stroke-width="1.8" />
                {{ p.title }}
                <Check v-if="app.wizard.preset === p.key" :size="14" style="margin-left: auto; color: var(--st-ok)" />
              </span>
              <span class="pd">{{ p.desc }}</span>
            </button>
          </div>

          <div class="section-label">功能选项（可直接在此微调）</div>
          <div class="card">
            <div class="row">
              <div class="row-main">
                <div class="row-title">纯文本剪贴板同步</div>
                <div class="row-desc">电脑 ⇄ 平板双向同步文本；文件和图片剪贴板会自动忽略</div>
              </div>
              <div class="row-side">
                <Switch v-model="app.profile.clipboard" @update:model-value="markCustom" />
              </div>
            </div>
            <div class="row">
              <div class="row-main">
                <div class="row-title">音频转发</div>
                <div class="row-desc">把平板播放声音通过 ADB 原始 PCM 送到电脑扬声器</div>
              </div>
              <div class="row-side">
                <Switch v-model="app.profile.audio" @update:model-value="markCustom" />
              </div>
            </div>
            <div v-if="app.profile.audio" class="row">
              <div class="row-main" style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px">
                <div class="field">
                  <label>延迟（ms）</label>
                  <input v-model.number="app.profile.audio_latency_ms" class="input" type="number" min="20" max="500" step="5" @input="markCustom" />
                </div>
                <div class="field">
                  <label>软件音量倍率</label>
                  <input v-model.number="app.profile.audio_volume" class="input" type="number" min="0.1" max="4" step="0.1" @input="markCustom" />
                </div>
                <div class="field">
                  <label>输出设备</label>
                  <select v-model="app.profile.audio_target" class="select" @change="markCustom">
                    <option :value="null">系统默认</option>
                    <option v-for="s in app.sinks" :key="s" :value="s">{{ s }}</option>
                    <option v-if="app.profile.audio_target && !app.sinks.includes(app.profile.audio_target)" :value="app.profile.audio_target">{{ app.profile.audio_target }}</option>
                  </select>
                </div>
              </div>
            </div>
            <div class="row">
              <div class="row-main">
                <div class="row-title">挂载平板存储</div>
                <div class="row-desc">把平板 /sdcard 通过 ADB + FUSE 挂到电脑目录（需要 python3-fuse）</div>
                <div v-if="app.profile.mount" style="margin-top: 8px; max-width: 340px">
                  <input v-model="app.profile.mountpoint" class="input input--mono" placeholder="~/tablet" @input="markCustom" />
                </div>
              </div>
              <div class="row-side">
                <Switch v-model="app.profile.mount" @update:model-value="markCustom" />
              </div>
            </div>
          </div>
        </motion.div>

        <!-- Step 3 -->
        <motion.div v-else key="s3" v-bind="rowEnter(0)">
          <div class="card">
            <div class="row">
              <div class="row-main">
                <div class="row-title">目标设备</div>
                <div class="row-desc mono" style="word-break: break-all">{{ deviceSummary }}</div>
              </div>
              <span class="chip" :class="app.devices.length ? 'green' : ''">
                {{ app.devices.length ? `${app.devices.length} 个设备在线` : "未检测到在线设备" }}
              </span>
            </div>
            <div class="row">
              <div class="row-main">
                <div class="row-title">使用场景</div>
                <div class="row-desc">{{ presetTitle }}</div>
              </div>
              <button class="btn btn--ghost btn--sm" type="button" @click="app.wizard.step = 2">修改</button>
            </div>
            <div class="row">
              <div class="row-main">
                <div class="row-title">功能配置</div>
                <div class="row-desc">{{ profileSummary().join("；") }}</div>
              </div>
              <button class="btn btn--ghost btn--sm" type="button" @click="app.wizard.step = 2">修改</button>
            </div>
            <div class="row">
              <div class="row-main">
                <div class="row-title">键盘切换键 / 鼠标侧键</div>
                <div class="row-desc">
                  <span class="kbd">{{ app.profile.toggle_key }}</span>
                  <span style="margin: 0 6px">或</span>
                  {{ mouseButtonLabels[app.profile.toggle_mouse_button] }}；之后可在“切换与鼠标”页继续调整。
                </div>
              </div>
            </div>
          </div>
          <div class="banner banner--info" style="margin-top: 12px">
            <Play :size="15" style="flex: none; margin-top: 2px" />
            <div>启动后桥接在后台运行并常驻系统托盘：关闭本窗口或终端不会停止；右键托盘图标可启动/停止/退出。</div>
          </div>
        </motion.div>
      </div>

      <div class="wizard-foot">
        <button
          v-if="app.wizard.step > 1"
          class="btn btn--ghost"
          type="button"
          :disabled="app.wizard.busy"
          @click="app.wizard.step--"
        >
          <ArrowLeft :size="14" /> 上一步
        </button>
        <span v-else />
        <div class="row-inline">
          <template v-if="app.wizard.step < 3">
            <button class="btn btn--solid" type="button" @click="app.wizard.step++">
              下一步 <ArrowRight :size="14" />
            </button>
          </template>
          <template v-else>
            <button class="btn btn--ghost" type="button" :disabled="app.wizard.busy" @click="finish(false)">仅保存</button>
            <button class="btn btn--solid" type="button" :disabled="app.wizard.busy" @click="finish(true)">
              <LoaderCircle v-if="app.wizard.busy" :size="14" class="spin" /><Play v-else :size="14" />
              保存并启动桥接
            </button>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>
