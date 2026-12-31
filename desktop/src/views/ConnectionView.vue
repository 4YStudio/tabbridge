<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { motion } from "motion-v";
import {
  Cable, CheckCircle2, CircleAlert, LoaderCircle, PenLine, PlugZap, QrCode, RefreshCw,
  Router, Smartphone, Unplug, Usb, Wifi, XCircle,
} from "lucide-vue-next";
import Modal from "@/components/Modal.vue";
import QrPairPanel from "@/components/QrPairPanel.vue";
import Switch from "@/components/Switch.vue";
import ViewHeader from "@/components/ViewHeader.vue";
import {
  app, applyAndRestart, discoverServices, errText, isRunning, refreshInfo,
  restartAdbServer, runConnectionAction, saveConfig, stopBridge, toast,
} from "@/store/app";
import { rowEnter } from "@/lib/motion";

const modal = ref(null); // "pair" | "connect" | "wifi" | null
const busy = ref(false);
const result = ref(null);

const pairForm = ref({ ip: "", pair_port: "", code: "", connect_port: "" });
const connectForm = ref({ address: "" });
const wifiForm = ref({ serial: "", port: 5555 });
const pairManual = ref(false);
const pairSelected = ref("");
let pairPollTimer = null;
let pairPolling = false;

const pairServices = computed(() => app.services.filter((s) => s.type === "pairing"));
const connectHint = computed(() => {
  const ip = pairForm.value.ip;
  if (!ip) return "";
  const conn = app.services.find((s) => s.type === "connect" && s.ip === ip);
  return conn ? conn.address : "";
});

function stopPairPoll() {
  if (pairPollTimer) { clearInterval(pairPollTimer); pairPollTimer = null; }
}
async function refreshPairDiscovery() {
  if (modal.value !== "pair" || pairManual.value || pairPolling) return;
  pairPolling = true;
  try {
    await discoverServices();
    const list = app.services.filter((s) => s.type === "pairing");
    if (!list.length || pairManual.value) return;
    const svc = list.find((s) => s.instance === pairSelected.value) || list[0];
    pairSelected.value = svc.instance;
    pairForm.value.ip = svc.ip;
    pairForm.value.pair_port = String(svc.port);
  } finally {
    pairPolling = false;
  }
}
function startPairPoll() {
  stopPairPoll();
  pairPollTimer = setInterval(refreshPairDiscovery, 1500);
}
function selectPairService(svc) {
  pairSelected.value = svc.instance;
  pairForm.value.ip = svc.ip;
  pairForm.value.pair_port = String(svc.port);
}
watch(pairManual, (manual) => {
  if (modal.value !== "pair") return;
  if (manual) {
    stopPairPoll();
  } else {
    refreshPairDiscovery();
    startPairPoll();
  }
});
onBeforeUnmount(stopPairPoll);

const usbEntries = computed(() => app.devices.filter((d) => !d.wireless));
const usbDevices = computed(() => usbEntries.value.map((d) => d.serial));
const wirelessDevices = computed(() => app.devices.filter((d) => d.wireless).map((d) => d.serial));
const connecting = computed(() => app.mdns.connecting || []);
const pairing = computed(() => app.mdns.pairing || []);
const savedHost = computed(() => (app.savedSerial.includes(":") ? app.savedSerial.split(":")[0] : ""));

function openModal(kind) {
  result.value = null;
  modal.value = kind;
  if (kind === "pair") {
    pairManual.value = false;
    pairSelected.value = "";
    pairForm.value = { ip: "", pair_port: "", code: "", connect_port: "" };
    stopPairPoll();
    refreshPairDiscovery();
    startPairPoll();
  } else if (kind === "connect") {
    connectForm.value = { address: app.savedSerial || connecting.value[0] || "" };
  } else if (kind === "wifi") {
    wifiForm.value = { serial: usbDevices.value[0] || "", port: 5555 };
  }
}
function closeModal() {
  if (busy.value) return;
  stopPairPoll();
  result.value = null;
  modal.value = null;
}

async function refreshStatus() {
  try {
    await refreshInfo(false);
    toast("连接状态已刷新", "success");
  } catch (err) {
    toast(errText(err), "error");
  }
}

async function run(action, payload) {
  busy.value = true;
  result.value = null;
  const res = await runConnectionAction(action, payload);
  result.value = res;
  busy.value = false;
}

function submitPair() {
  run("pair", {
    ip: pairForm.value.ip.trim(),
    pair_port: pairForm.value.pair_port.trim(),
    code: pairForm.value.code.trim(),
    connect_port: pairManual.value ? pairForm.value.connect_port.trim() : "",
  });
}
function submitConnect() {
  run("connect", { address: connectForm.value.address.trim() });
}
function submitWifi() {
  run("wifi", {
    serial: wifiForm.value.serial,
    port: Number(wifiForm.value.port) || 5555,
  });
}
async function disconnectAddress(addr) {
  busy.value = true;
  const res = await runConnectionAction("disconnect", { address: addr || "" });
  busy.value = false;
  result.value = res;
}

async function setPreferUsb(enabled) {
  app.preferUsb = !!enabled;
  try {
    await saveConfig(false);
    toast(
      app.preferUsb
        ? "已开启：自动优先 USB 有线（插 USB 自动切换，拔线回退无线）"
        : "已关闭：按当前设备设置连接",
      "success",
    );
  } catch (err) {
    toast(errText(err), "error", 5000);
  }
}

async function saveDefault() {
  try {
    await saveConfig(true);
  } catch (err) {
    toast(errText(err), "error", 5000);
  }
}

async function useDevice(serial) {
  app.serial = serial;
  try {
    await saveConfig(false);
    if (isRunning.value) {
      toast(`已切换到设备 ${serial}，正在重启桥接…`, "info");
      await applyAndRestart();
    } else {
      toast(`已设为默认设备：${serial}`, "success");
    }
  } catch (err) {
    toast(errText(err), "error", 5000);
  }
}

async function rescanUsb() {
  if (isRunning.value) await stopBridge();
  const res = await restartAdbServer();
  if (res.ok) await refreshInfo(false);
}

onMounted(async () => {
  try {
    await refreshInfo(false);
  } catch {
    /* 离线/无 adb 时保留已有界面信息 */
  }
});
</script>

<template>
  <div class="view">
    <div class="view-inner">
      <ViewHeader title="连接" subtitle="USB 有线直连、ADB 设备、无线调试配对与网络变化后的重连">
        <button class="btn btn--ghost" type="button" :disabled="app.connBusy" @click="refreshStatus">
          <RefreshCw :size="14" :class="{ spin: app.connBusy }" /> 刷新状态
        </button>
        <button class="btn btn--solid" type="button" :disabled="!!app.working" @click="applyAndRestart">
          保存并重启桥接
        </button>
      </ViewHeader>

      <motion.div class="card" v-bind="rowEnter(0)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">ADB 环境</div>
            <div class="row-desc mono">{{ app.adb || app.adbError || "未找到 adb" }}</div>
          </div>
          <span class="chip" :class="app.adb ? 'green' : 'blue'">{{ app.adb ? "可用" : "不可用" }}</span>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">当前已连接设备</div>
            <div v-if="app.devices.length" class="row-inline" style="margin-top: 7px">
              <button
                v-for="d in app.devices"
                :key="d.serial"
                type="button"
                class="chip"
                :class="[d.wireless ? 'blue' : 'green', { 'chip--on': app.serial === d.serial }]"
                style="cursor: pointer; border: 0; height: 26px"
                :title="`点击设为桥接设备（${d.wireless ? '无线' : 'USB 有线'}）`"
                @click="useDevice(d.serial)"
              >
                <Wifi v-if="d.wireless" :size="12" /><Usb v-else :size="12" />
                {{ d.serial }}（{{ d.wireless ? "无线" : "USB 有线" }}）
              </button>
            </div>
            <div v-else class="row-desc">{{ app.adbError || "当前没有已连接的 ADB 设备" }}</div>
            <div v-if="app.pendingDevices.length" class="banner banner--warn" style="margin-top: 8px">
              <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
              <div>
                检测到未就绪的 ADB 设备：
                <span v-for="p in app.pendingDevices" :key="p.serial" class="mono">{{ p.serial }}（{{ p.state }}） </span>
                <template v-if="app.pendingDevices.some((p) => p.state === 'unauthorized')">
                  — 请在平板上点击“允许 USB 调试”后刷新状态。
                </template>
              </div>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">mDNS 发现</div>
            <div class="row-desc" style="margin-top: 4px">
              <template v-if="app.services.length">
                <div v-for="svc in app.services" :key="svc.type + svc.address + svc.instance">
                  {{ svc.type === "pairing" ? "配对服务" : "连接服务" }}：
                  <span class="mono">{{ svc.address }}</span>
                  <span class="dim"> · {{ svc.instance }}<template v-if="svc.txt?.name"> · {{ svc.txt.name }}</template></span>
                </div>
              </template>
              <template v-else>没有发现无线调试服务（已尝试原始 mDNS / avahi / adb；部分网络会屏蔽 mDNS，可手动填写 IP 和端口）</template>
              <div v-if="app.usbIp" style="margin-top: 4px">USB 设备 Wi-Fi IP：<span class="mono">{{ app.usbIp }}</span></div>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">记住的默认设备</div>
            <div class="row-desc mono">{{ app.savedSerial || "尚未连接过设备" }}</div>
          </div>
          <div class="row-side">
            <button
              class="btn btn--ghost btn--sm btn--danger"
              type="button"
              :disabled="app.connBusy || (!wirelessDevices.length && !app.savedSerial.includes(':'))"
              @click="disconnectAddress(wirelessDevices[0] || app.savedSerial)"
            >
              <Unplug :size="13" /> 断开无线
            </button>
          </div>
        </div>
      </motion.div>

      <div class="section-label">USB 有线直连（更稳定、低延迟）</div>
      <motion.div class="card" v-bind="rowEnter(1)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">USB 有线连接</div>
            <div class="row-desc">
              用支持数据传输的 USB 线连接平板，在平板“开发者选项”打开“USB 调试”，并在弹窗中允许本机调试
              （USB 用途选“传输文件/MTP”）。有线连接不经过 Wi-Fi，比无线更稳、延迟更低，适合对鼠标手感要求高的场景。
            </div>

            <div v-if="usbEntries.length" style="display: flex; flex-direction: column; gap: 8px; margin-top: 10px">
              <div v-for="d in usbEntries" :key="d.serial" class="row-inline">
                <button
                  class="btn btn--solid btn--sm"
                  type="button"
                  :disabled="app.connBusy || !!app.working"
                  @click="useDevice(d.serial)"
                >
                  <Usb :size="13" /> 使用 USB 有线：{{ d.serial }}
                </button>
                <span v-if="app.serial === d.serial" class="chip green">
                  <CheckCircle2 :size="11" /> 当前默认
                </span>
                <span v-else class="dim" style="font-size: 11.5px">
                  {{ isRunning ? "点击后保存并重启桥接" : "点击后设为默认设备" }}
                </span>
              </div>
            </div>
            <template v-else>
              <div v-if="app.usbAdbInterfaces.length" class="banner banner--warn" style="margin-top: 10px">
                <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
                <div>
                  检测到 USB 设备
                  <b>{{ app.usbAdbInterfaces[0].product || app.usbAdbInterfaces[0].serial }}</b>
                  （<span class="mono">{{ app.usbAdbInterfaces[0].serial || "无序列号" }}</span>），
                  但 ADB 服务还没有识别它（libusb 偶尔会漏掉新插线的 USB 事件）。
                </div>
              </div>
              <div v-else class="row-desc" style="margin-top: 8px">
                未检测到 USB ADB 设备：请确认 USB 线支持数据传输、平板已打开“USB 调试”，插线后在平板上点“允许 USB 调试”。
              </div>
              <div class="row-inline" style="margin-top: 10px">
                <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="refreshStatus">
                  <RefreshCw :size="13" :class="{ spin: app.connBusy }" /> 刷新状态
                </button>
                <button
                  v-if="app.usbAdbInterfaces.length"
                  class="btn btn--solid btn--sm"
                  type="button"
                  :disabled="app.connBusy || !!app.working"
                  @click="rescanUsb"
                >
                  <LoaderCircle v-if="app.connBusy" :size="13" class="spin" /><Usb v-else :size="13" />
                  重新识别 USB（重启 ADB 服务）
                </button>
              </div>
              <div v-if="app.usbAdbInterfaces.length" class="dim" style="font-size: 11.5px; margin-top: 6px">
                重启 ADB 服务会短暂断开当前无线连接（若桥接正在运行会先停止）；识别出 USB 设备后点“使用 USB 有线”。
              </div>
            </template>
          </div>
        </div>
      </motion.div>

      <div class="section-label">网络变化后重新连接</div>
      <motion.div class="card" v-bind="rowEnter(1)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">扫码配对（二维码）</div>
            <div class="row-desc">推荐：电脑显示二维码，平板打开“无线调试 → 使用二维码配对设备”扫一扫，自动完成配对和连接，无需输入配对码和端口（Android 11+）</div>
          </div>
          <div class="row-side">
            <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="openModal('qr')">
              <QrCode :size="13" /> 显示二维码
            </button>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">无线调试配对（6 位配对码）</div>
            <div class="row-desc">平板打开“无线调试 → 使用配对码配对设备”，IP 和端口会自动发现，只需输入弹窗里的 6 位配对码；配对成功后自动查找连接端口</div>
          </div>
          <div class="row-side">
            <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="openModal('pair')">
              <Smartphone :size="13" /> 配对…
            </button>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">连接已配对的无线设备</div>
            <div class="row-desc">已经配对过、只是 IP 或端口变了：填写平板“无线调试”主页面上的 IP:端口，或从 mDNS 发现列表中选择</div>
          </div>
          <div class="row-side">
            <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="openModal('connect')">
              <Router :size="13" /> 连接…
            </button>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">从 USB 切换到无线</div>
            <div class="row-desc">USB 线连着平板时，读取平板 Wi-Fi IP 并执行 adb tcpip，切换成功后即可拔线；部分新 Android 不支持，请改用配对</div>
          </div>
          <div class="row-side">
            <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy || !usbDevices.length" @click="openModal('wifi')">
              <Cable :size="13" /> 切换…
            </button>
          </div>
        </div>
      </motion.div>

      <div class="section-label">桥接使用的设备</div>
      <motion.div class="card card-pad" v-bind="rowEnter(2)">
        <div class="field">
          <label>默认设备（留空 = 自动选择当前设备 / 自动重连上次无线设备）</label>
          <div class="row-inline">
            <input
              v-model="app.serial"
              class="input input--mono"
              style="flex: 1; min-width: 240px"
              list="tb-conn-devices"
              :placeholder="app.savedSerial || '自动（优先 USB 有线 / 回退无线）'"
            />
            <datalist id="tb-conn-devices">
              <option v-for="d in app.devices" :key="d.serial" :value="d.serial" />
              <option v-if="app.savedSerial" :value="app.savedSerial" />
            </datalist>
            <button class="btn btn--ghost btn--sm" type="button" @click="app.serial = ''">自动</button>
            <button class="btn btn--ghost btn--sm" type="button" @click="saveDefault">保存</button>
          </div>
          <span class="hint">选择“自动”时会使用上次记住的设备；无线地址断线后若同一 IP 端口变化，会尝试用 mDNS 重新发现。</span>
        </div>
        <div class="row" style="padding-left: 0; padding-right: 0; margin-top: 12px; border-top: 1px solid var(--line); padding-top: 12px">
          <div class="row-main">
            <div class="row-title">自动优先使用 USB 有线</div>
            <div class="row-desc">
              检测到 USB 有线 ADB 设备时自动优先用 USB（更稳、无 Wi-Fi 延迟抖动）；桥接运行中插入 USB 也会自动切到 USB；
              拔掉 USB 后自动回退到记住的无线地址{{ app.wirelessSerial ? `（${app.wirelessSerial}）` : "（尚无记录，需先用无线连接过一次）" }}。
              仅当“设备”留空（自动）或正在使用无线时生效。
            </div>
          </div>
          <div class="row-side">
            <Switch :model-value="app.preferUsb" @update:model-value="setPreferUsb" />
          </div>
        </div>
      </motion.div>
    </div>

    <!-- Pair modal -->
    <Modal v-if="modal === 'pair'" title="配对码配对（Android 11+）" @close="closeModal">
      <div class="banner banner--info">
        <Smartphone :size="15" style="flex: none; margin-top: 2px" />
        <div>
          在平板打开：<b>设置 → 开发者选项 → 无线调试 → 使用配对码配对设备</b>（保持弹窗打开）。
          IP、配对端口和连接端口都会自动获取，通常只需输入 <b>6 位配对码</b>。
        </div>
      </div>

      <div class="pair-detect" :class="{ ok: !pairManual && pairServices.length }">
        <PenLine v-if="pairManual" :size="15" />
        <LoaderCircle v-else-if="!pairServices.length" :size="15" class="spin" />
        <Wifi v-else :size="15" />
        <div style="flex: 1; min-width: 0">
          <div style="font-weight: 550">
            {{ pairManual ? "手动填写模式" : (pairServices.length ? "已自动发现配对服务" : "正在自动发现配对服务…") }}
          </div>
          <template v-if="pairManual">
            <div class="dim" style="font-size: 12px; margin-top: 2px">
              已停止自动发现。请输入平板配对弹窗里显示的 IP、配对端口和 6 位配对码。
            </div>
          </template>
          <template v-else>
            <div v-if="pairServices.length" class="row-inline" style="margin-top: 6px">
              <button
                v-for="svc in pairServices"
                :key="svc.instance"
                type="button"
                class="chip blue"
                :class="{ 'chip--on': pairSelected === svc.instance }"
                style="cursor: pointer; height: 26px; border: 0"
                @click="selectPairService(svc)"
              >{{ svc.address }} · {{ svc.instance }}</button>
            </div>
            <div v-else class="dim" style="font-size: 12px; margin-top: 2px">
              请确认平板和电脑在同一局域网，且平板上的配对弹窗已打开；若网络屏蔽了 mDNS，可展开下方“手动填写”
            </div>
          </template>
        </div>
      </div>

      <div class="row-inline" style="align-items: flex-end; gap: 12px">
        <div class="field" style="flex: 1; max-width: 260px">
          <label>配对码（平板弹窗里的 6 位数字）</label>
          <input
            v-model="pairForm.code"
            class="input input--mono qr-code-input"
            maxlength="12"
            placeholder="123456"
            autocomplete="off"
          />
        </div>
        <div v-if="!pairManual && connectHint" class="field" style="flex: 1">
          <label>自动发现的连接地址</label>
          <div class="chip blue" style="height: 34px; font-size: 12px">
            <Wifi :size="12" /> {{ connectHint }}
          </div>
        </div>
        <div v-else-if="!pairManual" class="field" style="flex: 1">
          <label>连接端口</label>
          <div class="dim" style="height: 34px; display: flex; align-items: center; font-size: 12px">
            配对成功后自动查找，无需填写
          </div>
        </div>
      </div>

      <label class="row-inline" style="font-size: 12px; color: var(--text-2); cursor: pointer; gap: 6px">
        <input v-model="pairManual" type="checkbox" style="accent-color: var(--fill)" />
        手动填写 IP / 端口（mDNS 不可用时）
      </label>

      <div v-if="pairManual" class="grid-2" style="gap: 10px">
        <div class="field">
          <label>平板 IP</label>
          <input v-model="pairForm.ip" class="input input--mono" list="tb-pair-ip" placeholder="192.168.x.x" />
          <datalist id="tb-pair-ip">
            <option v-for="a in pairing" :key="a" :value="a.split(':')[0]" />
            <option v-if="app.usbIp" :value="app.usbIp" />
            <option v-if="savedHost" :value="savedHost" />
          </datalist>
        </div>
        <div class="field">
          <label>配对端口（弹窗里的端口）</label>
          <input v-model="pairForm.pair_port" class="input input--mono" placeholder="例如 37215" />
        </div>
        <div class="field">
          <label>连接端口（可选）</label>
          <input v-model="pairForm.connect_port" class="input input--mono" placeholder="留空 = 配对后自动发现" />
        </div>
      </div>

      <div v-if="result" style="display: flex; flex-direction: column; gap: 8px">
        <div class="banner" :class="result.ok && result.address ? 'banner--ok' : result.ok ? 'banner--warn' : 'banner--error'">
          <CheckCircle2 v-if="result.ok && result.address" :size="15" style="flex: none; margin-top: 2px" />
          <XCircle v-else-if="!result.ok" :size="15" style="flex: none; margin-top: 2px" />
          <CircleAlert v-else :size="15" style="flex: none; margin-top: 2px" />
          <div>
            <div style="font-weight: 550">{{ result.message }}</div>
            <div v-if="result.address" class="mono" style="margin-top: 3px">{{ result.address }}</div>
          </div>
        </div>
        <div v-if="result.log?.length" class="action-log log-box">
          <div v-for="(l, i) in result.log" :key="i">{{ l }}</div>
        </div>
      </div>

      <template #foot>
        <button v-if="result?.ok && result.address" class="btn btn--solid" type="button" @click="closeModal">完成</button>
        <template v-else>
          <button class="btn btn--ghost" type="button" :disabled="busy" @click="closeModal">取消</button>
          <button class="btn btn--solid" type="button" :disabled="busy" @click="submitPair">
            <LoaderCircle v-if="busy" :size="14" class="spin" /><PlugZap v-else :size="14" />
            {{ result ? "重试配对" : "配对并连接" }}
          </button>
        </template>
      </template>
    </Modal>

    <!-- QR modal -->
    <Modal v-if="modal === 'qr'" title="扫码配对（二维码）" width="640px" @close="closeModal">
      <QrPairPanel />
      <template #foot>
        <button class="btn btn--solid" type="button" @click="closeModal">完成</button>
      </template>
    </Modal>

    <!-- Connect modal -->
    <Modal v-if="modal === 'connect'" title="连接已配对的无线设备" @close="closeModal">
      <div class="field">
        <label>无线调试地址（IP:端口）</label>
        <div class="row-inline">
          <input v-model="connectForm.address" class="input input--mono" style="flex: 1" list="tb-connect-list" placeholder="192.168.1.20:37001" />
          <datalist id="tb-connect-list">
            <option v-for="a in connecting" :key="a" :value="a" />
            <option v-if="app.savedSerial" :value="app.savedSerial" />
          </datalist>
          <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="refreshStatus">
            <RefreshCw :size="13" :class="{ spin: app.connBusy }" /> 重新发现
          </button>
        </div>
        <span class="hint">填写平板“无线调试”主页面上的“IP 地址和端口”（不是配对端口）。只填 IP 时也会尝试 mDNS 找端口。</span>
      </div>
      <div v-if="connecting.length" class="row-inline">
        <button
          v-for="a in connecting"
          :key="a"
          type="button"
          class="chip blue"
          style="cursor: pointer; height: 26px; border: 0"
          @click="connectForm.address = a"
        >{{ a }}</button>
      </div>
      <div v-if="result" style="display: flex; flex-direction: column; gap: 8px">
        <div class="banner" :class="result.ok ? 'banner--ok' : 'banner--error'">
          <CheckCircle2 v-if="result.ok" :size="15" style="flex: none; margin-top: 2px" />
          <XCircle v-else :size="15" style="flex: none; margin-top: 2px" />
          <div>
            <div style="font-weight: 550">{{ result.message }}</div>
            <div v-if="result.address" class="mono" style="margin-top: 3px">{{ result.address }}</div>
          </div>
        </div>
        <div v-if="result.log?.length" class="action-log log-box">
          <div v-for="(l, i) in result.log" :key="i">{{ l }}</div>
        </div>
      </div>
      <template #foot>
        <button v-if="result?.ok" class="btn btn--solid" type="button" @click="closeModal">完成</button>
        <template v-else>
          <button class="btn btn--ghost" type="button" :disabled="busy" @click="closeModal">取消</button>
          <button class="btn btn--solid" type="button" :disabled="busy" @click="submitConnect">
            <LoaderCircle v-if="busy" :size="14" class="spin" /><Router v-else :size="14" />
            {{ result ? "重试连接" : "连接并保存" }}
          </button>
        </template>
      </template>
    </Modal>

    <!-- Wifi modal -->
    <Modal v-if="modal === 'wifi'" title="从 USB 切换到无线（adb tcpip）" @close="closeModal">
      <div class="banner banner--warn">
        <CircleAlert :size="15" style="flex: none; margin-top: 2px" />
        <div>需先用 USB 线连接平板并允许 USB 调试。切换成功后会读取平板 Wi-Fi IP、保存无线地址，之后可以拔掉 USB 线。部分新 Android 不允许 adb tcpip，此时请改用无线配对。</div>
      </div>
      <div class="grid-2" style="gap: 10px">
        <div class="field">
          <label>USB 设备</label>
          <select v-model="wifiForm.serial" class="select">
            <option v-for="s in usbDevices" :key="s" :value="s">{{ s }}</option>
          </select>
        </div>
        <div class="field">
          <label>TCP 端口</label>
          <input v-model.number="wifiForm.port" class="input input--mono" type="number" min="1024" max="65535" />
        </div>
      </div>
      <div v-if="result" style="display: flex; flex-direction: column; gap: 8px">
        <div class="banner" :class="result.ok ? 'banner--ok' : 'banner--error'">
          <CheckCircle2 v-if="result.ok" :size="15" style="flex: none; margin-top: 2px" />
          <XCircle v-else :size="15" style="flex: none; margin-top: 2px" />
          <div>
            <div style="font-weight: 550">{{ result.message }}</div>
            <div v-if="result.address" class="mono" style="margin-top: 3px">{{ result.address }}</div>
          </div>
        </div>
        <div v-if="result.log?.length" class="action-log log-box">
          <div v-for="(l, i) in result.log" :key="i">{{ l }}</div>
        </div>
      </div>
      <template #foot>
        <button v-if="result?.ok" class="btn btn--solid" type="button" @click="closeModal">完成</button>
        <template v-else>
          <button class="btn btn--ghost" type="button" :disabled="busy" @click="closeModal">取消</button>
          <button class="btn btn--solid" type="button" :disabled="busy" @click="submitWifi">
            <LoaderCircle v-if="busy" :size="14" class="spin" /><Cable v-else :size="14" />
            {{ result ? "重试切换" : "切换并连接" }}
          </button>
        </template>
      </template>
    </Modal>
  </div>
</template>
