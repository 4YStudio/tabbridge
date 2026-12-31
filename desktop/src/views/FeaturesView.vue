<script setup>
import { computed } from "vue";
import { motion } from "motion-v";
import {
  Briefcase, Check, FileDown, FolderOpen, MonitorPlay, RefreshCw, Save,
  Sparkles, Volume2, Zap,
} from "lucide-vue-next";
import Switch from "@/components/Switch.vue";
import ViewHeader from "@/components/ViewHeader.vue";
import {
  PRESETS, app, applyPreset, applyAndRestart, saveConfig, errText,
  refreshInfo, setAutostart, toast,
} from "@/store/app";
import { rowEnter } from "@/lib/motion";

const P_ICONS = { daily: Sparkles, office: Briefcase, media: MonitorPlay, light: Zap };
const activePreset = computed(() => app.wizard.preset);

async function onSave() {
  try { await saveConfig(true); } catch (err) { toast(errText(err), "error", 5000); }
}
async function refreshSinks() {
  try { await refreshInfo(false); toast("已刷新输出设备", "success"); }
  catch (err) { toast(errText(err), "error"); }
}
</script>

<template>
  <div class="view">
    <div class="view-inner">
      <ViewHeader title="场景与功能" subtitle="剪贴板 · 音频转发 · 存储挂载">
        <button class="btn btn--ghost" type="button" @click="onSave"><Save :size="14" /> 保存设置</button>
        <button class="btn btn--solid" type="button" :disabled="!!app.working" @click="applyAndRestart">保存并重启桥接</button>
      </ViewHeader>

      <div class="section-label">使用场景预设</div>
      <motion.div class="preset-grid" v-bind="rowEnter(0)">
        <button
          v-for="p in PRESETS"
          :key="p.key"
          type="button"
          class="preset-card"
          :class="{ active: activePreset === p.key }"
          @click="applyPreset(p.key)"
        >
          <span class="pt">
            <component :is="P_ICONS[p.key]" :size="15" :stroke-width="1.8" />
            {{ p.title }}
            <Check v-if="activePreset === p.key" :size="14" style="margin-left: auto; color: var(--st-ok)" />
          </span>
          <span class="pd">{{ p.desc }}</span>
        </button>
      </motion.div>

      <div class="section-label">同步与功能</div>
      <motion.div class="card" v-bind="rowEnter(1)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">纯文本剪贴板双向同步</div>
            <div class="row-desc">电脑 ⇄ 平板自动同步文本；复制文件/图片/URI 列表会自动忽略，不会把路径当文本发送</div>
          </div>
          <div class="row-side">
            <Switch v-model="app.profile.clipboard" />
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">音频转发</div>
            <div class="row-desc">把平板播放声音通过 ADB 原始 PCM 流送到电脑扬声器；转发时平板自身扬声器静音</div>
          </div>
          <div class="row-side">
            <Switch v-model="app.profile.audio" />
          </div>
        </div>
        <template v-if="app.profile.audio">
          <div class="row">
            <div class="row-main" style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
              <div class="field">
                <label>音频延迟（毫秒）</label>
                <input v-model.number="app.profile.audio_latency_ms" class="input" type="number" min="20" max="500" step="5" />
                <span class="hint">电脑端缓冲延迟；稳定网络可试 30–40ms，默认 50ms</span>
              </div>
              <div class="field">
                <label>软件音量倍率</label>
                <div class="row-inline">
                  <input v-model.number="app.profile.audio_volume" class="slider" type="range" min="0.1" max="4" step="0.1" style="flex: 1" />
                  <span class="mono" style="width: 42px; text-align: right">×{{ Number(app.profile.audio_volume).toFixed(1) }}</span>
                </div>
                <span class="hint">1.0 为原始音量；声音偏小可调 1.5–2.0，过大可能削波</span>
              </div>
            </div>
          </div>
          <div class="row">
            <div class="row-main">
              <div class="field">
                <label>音频输出设备</label>
                <div class="row-inline">
                  <select v-model="app.profile.audio_target" class="select" style="flex: 1; min-width: 220px">
                    <option :value="null">系统默认输出</option>
                    <option v-for="s in app.sinks" :key="s" :value="s">{{ s }}</option>
                    <option v-if="app.profile.audio_target && !app.sinks.includes(app.profile.audio_target)" :value="app.profile.audio_target">{{ app.profile.audio_target }}（当前）</option>
                  </select>
                  <button class="btn btn--ghost btn--sm" type="button" :disabled="app.connBusy" @click="refreshSinks">
                    <RefreshCw :size="13" :class="{ spin: app.connBusy }" /> 刷新
                  </button>
                </div>
                <span class="hint">默认跟随系统输出；蓝牙耳机本身延迟较高（100–300ms），建议使用模拟扬声器</span>
              </div>
            </div>
          </div>
        </template>
        <div class="row">
          <div class="row-main">
            <div class="row-title">挂载平板存储</div>
            <div class="row-desc">把平板 /sdcard 通过 ADB + FUSE 挂载到电脑目录（依赖 python3-fuse、fuse3）</div>
          </div>
          <div class="row-side">
            <Switch v-model="app.profile.mount" />
          </div>
        </div>
        <div v-if="app.profile.mount" class="row">
          <div class="row-main">
            <div class="field">
              <label>挂载目录</label>
              <div class="row-inline">
                <FolderOpen :size="15" class="muted" />
                <input v-model="app.profile.mountpoint" class="input input--mono" style="flex: 1" placeholder="~/tablet" />
              </div>
              <span class="hint">下载/拷贝文件会先缓存在本地，关闭文件后通过 adb push 上传到平板</span>
            </div>
          </div>
        </div>
      </motion.div>

      <div class="section-label">网络共享</div>
      <motion.div class="card" v-bind="rowEnter(2)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">USB 网络共享（让平板使用电脑的网络）</div>
            <div class="row-desc">
              通过 Gnirehtet（Android VpnService + adb reverse）把电脑的网络反向共享给平板，平板所有 App 都能上网；
              首次启用会自动往平板安装 Gnirehtet 辅助 App（开源 Apache-2.0，约 24KB）。建议配合 USB 有线连接（更稳且不占 Wi-Fi）。
              停止/退出桥接时会自动清理平板的 VPN。
            </div>
            <div v-if="app.profile.tether" class="row-inline" style="margin-top: 8px">
              <span class="chip blue">需要重启桥接后生效</span>
              <span class="dim" style="font-size: 11.5px">
                {{ app.devices.some((d) => !d.wireless) ? "已检测到 USB 设备，适合开启" : "当前未检测到 USB ADB 设备；无线也能用但速度受 Wi-Fi 限制" }}
              </span>
            </div>
          </div>
          <div class="row-side">
            <Switch v-model="app.profile.tether" />
          </div>
        </div>
      </motion.div>

      <div class="section-label">高级与系统</div>
      <motion.div class="card" v-bind="rowEnter(2)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">详细日志</div>
            <div class="row-desc">输出 adb / scrcpy-server 的调试日志（--verbose），排查问题时开启</div>
          </div>
          <div class="row-side">
            <Switch v-model="app.verbose" />
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">登录桌面时自动启动</div>
            <div class="row-desc">写入 ~/.config/autostart/tabbridge-tray.desktop，登录后在托盘后台运行</div>
          </div>
          <div class="row-side">
            <Switch :model-value="app.autostart" @update:model-value="setAutostart" />
          </div>
        </div>
      </motion.div>

      <div class="row-inline" style="justify-content: flex-end; margin-top: 16px">
        <button class="btn btn--ghost" type="button" @click="onSave"><Save :size="14" /> 保存设置</button>
        <button class="btn btn--solid" type="button" :disabled="!!app.working" @click="applyAndRestart">保存并重启桥接</button>
      </div>
    </div>
  </div>
</template>
