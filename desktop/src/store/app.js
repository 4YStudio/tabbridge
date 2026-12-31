import { computed, reactive } from "vue";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

export const DEFAULT_PROFILE = {
  audio: true,
  mount: true,
  clipboard: true,
  mountpoint: "~/tablet",
  audio_latency_ms: 50,
  audio_volume: 1.0,
  audio_target: null,
  toggle_key: "KEY_INSERT",
  toggle_mouse_button: "forward",
  edge_monitor: null,
  edge_side: "right",
  mouse_scale: 1.0,
  mouse_hz: 125.0,
  tether: false,
  probe_seconds: 2.0,
};

export const PRESETS = [
  {
    key: "daily",
    title: "日常全套",
    desc: "键鼠 + 剪贴板 + 音频转发 + 挂载 ~/tablet",
    icon: "sparkles",
    overrides: {},
  },
  {
    key: "office",
    title: "办公 / 传文件",
    desc: "键鼠 + 剪贴板 + 存储挂载，不转发音频",
    icon: "briefcase",
    overrides: { audio: false, mount: true, clipboard: true },
  },
  {
    key: "media",
    title: "影音娱乐",
    desc: "键鼠 + 剪贴板 + 音频（40ms 低延迟）+ 挂载",
    icon: "play",
    overrides: { audio: true, audio_latency_ms: 40, mount: true, clipboard: true },
  },
  {
    key: "light",
    title: "轻量键鼠",
    desc: "只做键鼠 + 剪贴板，不开音频和挂载",
    icon: "mouse-pointer",
    overrides: { audio: false, mount: false, clipboard: true },
  },
];

export const STATUS_META = {
  stopped: { label: "已停止", tone: "idle", color: "var(--st-idle)" },
  starting: { label: "正在启动…", tone: "warn", color: "var(--st-warn)" },
  reconnecting: { label: "正在自动重连…", tone: "warn", color: "var(--st-warn)" },
  host: { label: "运行中 · 电脑模式", tone: "ok", color: "var(--st-ok)" },
  tablet: { label: "运行中 · 平板模式", tone: "tablet", color: "var(--st-tablet)" },
  error: { label: "已退出（出错）", tone: "err", color: "var(--st-err)" },
};

export const app = reactive({
  booting: true,
  bootError: "",
  view: "home",
  version: "",
  adb: "",
  adbError: "",
  devices: [],
  pendingDevices: [],
  usbAdbInterfaces: [],
  services: [],
  mdns: { pairing: [], connecting: [] },
  usbIp: "",
  savedSerial: "",
  savedHost: "",
  sinks: [],
  monitors: [],
  toggleKeys: [],
  profile: { ...DEFAULT_PROFILE },
  serial: "",
  preferUsb: true,
  wirelessSerial: "",
  verbose: false,
  bridgeState: "stopped",
  lastError: "",
  bridgeWarning: "",
  working: "",
  connBusy: false,
  logs: [],
  autostart: false,
  themeMode: localStorage.getItem("tb-theme") || "system",
  toasts: [],
  wizard: {
    step: 1,
    method: "auto",
    preset: "daily",
    custom: false,
    result: null,
    resultOk: null,
    busy: false,
    pair: { ip: "", pair_port: "", code: "", connect_port: "" },
    connect: { address: "" },
    wifi: { serial: "", port: 5555 },
  },
});

let darkQuery = null;
let listenersReady = false;
let logSeq = 0;

export const isDark = computed(() => {
  if (app.themeMode === "dark") return true;
  if (app.themeMode === "light") return false;
  return darkQuery ? darkQuery.matches : false;
});

export const isRunning = computed(() =>
  ["starting", "reconnecting", "host", "tablet"].includes(app.bridgeState),
);

export const statusMeta = computed(
  () => STATUS_META[app.bridgeState] || STATUS_META.stopped,
);

export const navBadgeClass = computed(() => {
  switch (app.bridgeState) {
    case "host":
      return "ok";
    case "tablet":
      return "tablet";
    case "starting":
    case "reconnecting":
      return "warn";
    case "error":
      return "err";
    default:
      return "";
  }
});

export function applyTheme() {
  const root = document.documentElement;
  root.dataset.theme = isDark.value ? "dark" : "light";
}

export function setTheme(mode) {
  app.themeMode = mode;
  localStorage.setItem("tb-theme", mode);
  applyTheme();
}

export function initTheme() {
  darkQuery = window.matchMedia("(prefers-color-scheme: dark)");
  darkQuery.addEventListener("change", () => {
    if (app.themeMode === "system") applyTheme();
  });
  applyTheme();
}

export function errText(err) {
  if (!err) return "未知错误";
  if (typeof err === "string") return err;
  if (err.message) return err.message;
  return String(err);
}

export function toast(message, kind = "info", timeout = 3600) {
  const id = ++logSeq;
  app.toasts.push({ id, message, kind });
  window.setTimeout(() => dismissToast(id), timeout);
}

export function dismissToast(id) {
  const idx = app.toasts.findIndex((t) => t.id === id);
  if (idx >= 0) app.toasts.splice(idx, 1);
}

export function uiLog(message) {
  try {
    invoke("write_ui_log", { line: `${new Date().toLocaleTimeString()} ${message}` }).catch(() => {});
  } catch {
    /* not fatal */
  }
}

export function pushLog(line, kind) {
  if (line === undefined || line === null) return;
  const text = String(line);
  let level = kind || "";
  if (!level) {
    if (/错误|失败|Traceback|异常/.test(text)) level = "err";
    else if (/警告/.test(text)) level = "warn";
  }
  app.logs.push({ id: ++logSeq, text, level });
  if (app.logs.length > 4000) app.logs.splice(0, app.logs.length - 4000);
}

export function clearLogs() {
  app.logs.splice(0, app.logs.length);
}

export async function loadLogHistory(lines = 400) {
  try {
    const text = await invoke("read_log_tail", { lines });
    const rows = String(text || "").split("\n").filter((l) => l.trim());
    const history = rows.map((textLine, idx) => ({
      id: -(idx + 1),
      text: textLine,
      level: /错误|失败|Traceback|异常|PANIC|error/i.test(textLine)
        ? "err"
        : /警告|warn/i.test(textLine)
          ? "warn"
          : "",
      fromFile: true,
    }));
    if (!history.length) {
      toast("全局日志文件为空", "info");
      return 0;
    }
    app.logs.splice(0, 0, ...history);
    if (app.logs.length > 4000) app.logs.splice(0, app.logs.length - 4000);
    toast(`已载入全局日志最后 ${history.length} 行`, "success");
    return history.length;
  } catch (err) {
    toast(errText(err), "error", 5000);
    return 0;
  }
}

export async function getLogPath() {
  try {
    return await invoke("log_path_info");
  } catch {
    return { dir: "", file: "" };
  }
}

export async function openLogDir() {
  try {
    const res = await invoke("open_log_dir");
    if (res?.dir) toast(`已打开日志目录：${res.dir}`, "info", 5000);
  } catch (err) {
    toast(errText(err), "error", 5000);
  }
}

export function detectPreset(profile) {
  const p = profile || {};
  for (const preset of PRESETS) {
    const merged = { ...DEFAULT_PROFILE, ...preset.overrides };
    const keys = ["audio", "mount", "clipboard", "audio_latency_ms"];
    if (keys.every((k) => String(p[k]) === String(merged[k]))) return preset.key;
  }
  return "";
}

function applyInfo(info, loadConfig) {
  app.version = info.version || "";
  app.adb = info.adb || "";
  app.adbError = info.adb_error || "";
  app.devices = info.devices || [];
  app.pendingDevices = info.pending_devices || [];
  app.usbAdbInterfaces = info.usb_adb_interfaces || [];
  app.services = info.services || [];
  app.mdns = info.mdns || { pairing: [], connecting: [] };
  app.usbIp = info.usb_ip || "";
  app.sinks = info.sinks || [];
  app.monitors = info.monitors || [];
  app.toggleKeys = info.toggle_keys || [];
  app.savedSerial = info.saved_serial || "";
  app.savedHost = info.saved_host || "";
  if (loadConfig) {
    const merged = { ...DEFAULT_PROFILE, ...(info.profile || {}) };
    for (const key of Object.keys(DEFAULT_PROFILE)) {
      if (merged[key] === undefined || merged[key] === null) {
        if (key !== "audio_target" && key !== "edge_monitor") merged[key] = DEFAULT_PROFILE[key];
      }
    }
    Object.assign(app.profile, merged);
    app.profile.tether = !!merged.tether;
    app.wizard.preset = detectPreset(merged);
    app.serial = info.saved_serial || "";
    app.preferUsb = info.prefer_usb !== false;
    app.wirelessSerial = info.wireless_serial || "";
    app.verbose = !!info.verbose;
  }
}

export async function refreshInfo(loadConfig = false) {
  const info = await invoke("get_info");
  applyInfo(info, loadConfig);
  return info;
}

function profilePayload() {
  return {
    ...app.profile,
    mountpoint: app.profile.mountpoint || "~/tablet",
    audio_target: app.profile.audio_target || null,
    edge_monitor: app.profile.edge_monitor || null,
  };
}

export async function saveConfig(notify = true) {
  uiLog(`ui: 保存设置 mouse_hz=${app.profile.mouse_hz} audio=${app.profile.audio} mount=${app.profile.mount} clipboard=${app.profile.clipboard}`);
  const res = await invoke("save_config", {
    payload: JSON.stringify({
      profile: profilePayload(),
      serial: app.serial,
      prefer_usb: app.preferUsb,
      verbose: app.verbose,
    }),
  });
  if (res.profile) Object.assign(app.profile, res.profile);
  if (res.saved_serial) {
    app.savedSerial = res.saved_serial;
    app.savedHost = res.saved_serial.includes(":") ? res.saved_serial.split(":")[0] : "";
  }
  if (typeof res.verbose === "boolean") app.verbose = res.verbose;
  if (typeof res.prefer_usb === "boolean") app.preferUsb = res.prefer_usb;
  if (typeof res.wireless_serial === "string") app.wirelessSerial = res.wireless_serial;
  if (res.warnings?.length) res.warnings.forEach((w) => toast(w, "error", 5000));
  if (notify) toast("设置已保存", "success");
  return res;
}

export async function startBridge() {
  if (app.working) return;
  app.working = "start";
  uiLog(`ui: 启动桥接 (serial=${app.serial || "auto"}, mouse_hz=${app.profile.mouse_hz})`);
  try {
    await saveConfig(false);
    await invoke("start_bridge", {
      payload: JSON.stringify({
        profile: profilePayload(),
        serial: app.serial,
        prefer_usb: app.preferUsb,
        verbose: app.verbose,
      }),
    });
  } catch (err) {
    toast(errText(err), "error", 6000);
  } finally {
    app.working = "";
  }
}

export async function stopBridge() {
  if (app.working) return;
  app.working = "stop";
  uiLog("ui: 停止桥接");
  try {
    await invoke("stop_bridge");
  } catch (err) {
    toast(errText(err), "error", 6000);
  } finally {
    app.working = "";
  }
}

export async function applyAndRestart() {
  if (app.working) return;
  await startBridge();
}

export async function callAction(action, payload = {}) {
  return invoke("connection_action", {
    action,
    payload: JSON.stringify(payload || {}),
  });
}

export async function discoverServices() {
  try {
    const res = await callAction("discover", {});
    if (res.ok) {
      app.services = res.services || [];
      app.mdns = res.mdns || app.mdns;
    }
    return res;
  } catch (err) {
    return { ok: false, message: errText(err), services: [] };
  }
}

export async function restartAdbServer() {
  app.connBusy = true;
  try {
    const res = await callAction("restart-adb", {});
    (res.log || []).forEach((line) => pushLog(line));
    await refreshInfo(false);
    if (res.ok) toast(res.message || "ADB 服务已重启", "success");
    else toast(res.message || "重启 ADB 服务失败", "error", 6000);
    return res;
  } catch (err) {
    toast(errText(err), "error", 6000);
    return { ok: false, message: errText(err) };
  } finally {
    app.connBusy = false;
  }
}

export async function runConnectionAction(action, payload) {
  app.connBusy = true;
  uiLog(`ui: 连接操作 ${action} ${JSON.stringify(payload || {})}`);
  try {
    const res = await callAction(action, payload);
    (res.log || []).forEach((line) => pushLog(line));
    if (res.ok) {
      if (res.address) {
        app.serial = res.address;
      }
      await refreshInfo(false);
      if (res.address) {
        app.savedSerial = res.address;
        app.savedHost = res.address.includes(":") ? res.address.split(":")[0] : "";
      }
      toast(res.message || "操作成功", "success");
    } else {
      toast(res.message || "操作失败", "error", 6000);
    }
    return res;
  } catch (err) {
    const res = { ok: false, message: errText(err), log: [] };
    toast(res.message, "error", 6000);
    return res;
  } finally {
    app.connBusy = false;
  }
}

export async function setAutostart(enabled) {
  try {
    const res = await invoke("set_autostart", { enabled });
    app.autostart = !!res.enabled;
    toast(app.autostart ? "已设置登录桌面自动启动" : "已取消自动启动", "success");
  } catch (err) {
    toast(errText(err), "error", 5000);
    app.autostart = !enabled;
  }
}

export function applyPreset(key) {
  const preset = PRESETS.find((p) => p.key === key);
  if (!preset) return;
  uiLog(`ui: 套用预设 ${key}`);
  Object.assign(app.profile, { ...DEFAULT_PROFILE, ...preset.overrides });
  app.wizard.preset = key;
}

export function profileSummary(p = app.profile) {
  const parts = [];
  parts.push(`剪贴板${p.clipboard ? "开" : "关"}`);
  if (p.audio) {
    let a = `音频 ${p.audio_latency_ms}ms ×${Number(p.audio_volume).toString()}`;
    if (p.audio_target) a += ` → ${p.audio_target}`;
    parts.push(a);
  } else {
    parts.push("音频关");
  }
  parts.push(p.mount ? `挂载 ${p.mountpoint}` : "挂载关");
  return parts;
}

export const mouseButtonLabels = {
  forward: "鼠标前进侧键",
  back: "鼠标后退侧键",
  both: "两个侧键",
  none: "禁用",
};

export function applyBridgeState(payload) {
  const prev = app.bridgeState;
  const next = payload.state || "stopped";
  app.bridgeState = next;
  if (next === "starting") app.bridgeWarning = "";
  if (next === "reconnecting") {
    if (payload.lastError) app.lastError = payload.lastError;
    if (prev !== "reconnecting") {
      const reason = payload.lastError ? `\n${payload.lastError}` : "";
      toast(`与平板的连接断开，正在自动重连…${reason}`, "info", 5000);
    }
    return;
  }
  app.lastError = payload.lastError || "";
  if (next === "tablet" && prev !== "tablet") {
    if (prev === "reconnecting") toast("已自动重新连接（平板模式）", "success");
    else toast("已进入平板模式：键鼠交给平板", "info");
  } else if (next === "host" && prev === "tablet") {
    toast("已回到电脑模式", "info");
  } else if (next === "host" && prev === "starting") {
    toast("桥接已启动（电脑模式）", "success");
  } else if (next === "host" && prev === "reconnecting") {
    toast("已自动重新连接（电脑模式）", "success");
  } else if (next === "error") {
    toast(app.lastError || "桥接异常退出", "error", 7000);
  }
  if ((next === "host" || next === "tablet") && prev === "reconnecting") {
    refreshInfo(false)
      .then(() => {
        if (
          app.savedSerial &&
          app.serial !== app.savedSerial &&
          !app.devices.some((d) => d.serial === app.serial)
        ) {
          app.serial = app.savedSerial;
        }
      })
      .catch(() => {});
  }
}

async function handleTrayAction(action) {
  if (action === "open") return;
  if (action === "toggle") {
    if (isRunning.value) await stopBridge();
    else await startBridge();
  } else if (action === "restart") {
    await startBridge();
  }
}

async function setupListeners() {
  if (listenersReady) return;
  listenersReady = true;
  await listen("bridge-log", (ev) => pushLog(ev.payload));
  await listen("bridge-state", (ev) => applyBridgeState(ev.payload || {}));
  await listen("bridge-warning", (ev) => {
    const msg = (ev.payload && ev.payload.message) || "";
    if (!msg) return;
    app.bridgeWarning = msg;
    toast(msg.replace(/^警告：/, ""), "error", 6000);
  });
  await listen("bridge-reconnect", (ev) => {
    const p = ev.payload || {};
    pushLog(`（自动重连 ${p.attempt}/${p.max}，等待 ${p.delayMs}ms）`);
  });
  await listen("tray-action", (ev) => handleTrayAction(ev.payload));
}

export async function bootstrap() {
  initTheme();
  try {
    const [info, status, autostart] = await Promise.all([
      invoke("get_info"),
      invoke("bridge_status"),
      invoke("get_autostart"),
    ]);
    applyInfo(info, true);
    app.bridgeState = status.state || "stopped";
    app.lastError = status.lastError || "";
    app.autostart = !!autostart;
  } catch (err) {
    app.bootError = errText(err);
  } finally {
    window.setTimeout(() => {
      app.booting = false;
    }, 160);
  }
  await setupListeners();
}
