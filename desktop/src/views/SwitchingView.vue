<script setup>
import { computed } from "vue";
import { motion } from "motion-v";
import { Check, Keyboard, MousePointerClick, Save } from "lucide-vue-next";
import Segmented from "@/components/Segmented.vue";
import Switch from "@/components/Switch.vue";
import ViewHeader from "@/components/ViewHeader.vue";
import {
  app, applyAndRestart, errText, mouseButtonLabels, saveConfig, toast,
} from "@/store/app";
import { rowEnter } from "@/lib/motion";

const commonKeys = ["KEY_INSERT", "KEY_F12", "KEY_PAUSE", "KEY_SCROLLLOCK", "KEY_F11"];
const mouseOptions = Object.entries(mouseButtonLabels).map(([value, label]) => ({ value, label }));
const sideOptions = [
  { value: "right", label: "右边缘" },
  { value: "left", label: "左边缘" },
  { value: "top", label: "上边缘" },
  { value: "bottom", label: "下边缘" },
];
const keyValid = computed(() => !app.toggleKeys.length || app.toggleKeys.includes(app.profile.toggle_key));

const monitorNames = computed(() => app.monitors.map((m) => m.name));

async function onSave() {
  try { await saveConfig(true); } catch (err) { toast(errText(err), "error", 5000); }
}
</script>

<template>
  <div class="view">
    <div class="view-inner">
      <ViewHeader title="切换与鼠标" subtitle="键盘切换键 · 鼠标侧键 · 速度与边缘穿越">
        <button class="btn btn--ghost" type="button" @click="onSave"><Save :size="14" /> 保存设置</button>
        <button class="btn btn--solid" type="button" :disabled="!!app.working" @click="applyAndRestart">保存并重启桥接</button>
      </ViewHeader>

      <div class="section-label">切换控制权</div>
      <motion.div class="card" v-bind="rowEnter(0)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">键盘切换键</div>
            <div class="row-desc">按下并松开该键，在“电脑模式”和“平板模式”之间切换；这个键不会发送给平板</div>
            <div class="row-inline" style="margin-top: 8px">
              <input
                v-model.lazy.trim="app.profile.toggle_key"
                class="input input--mono"
                style="width: 210px"
                list="tb-toggle-keys"
                placeholder="KEY_INSERT"
              />
              <datalist id="tb-toggle-keys">
                <option v-for="k in app.toggleKeys" :key="k" :value="k" />
              </datalist>
              <button v-for="k in commonKeys" :key="k" type="button" class="chip" :class="{ 'chip--on': app.profile.toggle_key === k }" style="cursor: pointer; height: 26px; border: 0" @click="app.profile.toggle_key = k">
                <Keyboard :size="11" /> {{ k.replace("KEY_", "") }}
              </button>
            </div>
            <div v-if="!keyValid" class="banner banner--error" style="margin-top: 8px">
              未知按键名 {{ app.profile.toggle_key }}，保存时会被改回 KEY_INSERT
            </div>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">鼠标侧键切换</div>
            <div class="row-desc">在松开侧键时切换模式；平板模式下侧键点击会被拦截、不会传给 Android</div>
            <div style="margin-top: 10px; max-width: 420px">
              <Segmented v-model="app.profile.toggle_mouse_button" :options="mouseOptions" fill />
            </div>
          </div>
        </div>
      </motion.div>

      <div class="section-label">鼠标</div>
      <motion.div class="card" v-bind="rowEnter(1)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">鼠标速度倍率</div>
            <div class="row-desc">平板模式下鼠标移动的缩放系数；Android 系统也有自己的指针加速</div>
            <div class="row-inline" style="margin-top: 10px; max-width: 520px">
              <input v-model.number="app.profile.mouse_scale" class="slider" type="range" min="0.2" max="3" step="0.05" style="flex: 1" />
              <span class="mono" style="width: 54px; text-align: right">×{{ Number(app.profile.mouse_scale).toFixed(2) }}</span>
              <button class="btn btn--ghost btn--sm" type="button" @click="app.profile.mouse_scale = 1.0">重置 1.0</button>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">鼠标上报频率</div>
            <div class="row-desc">
              把硬件的高频移动事件合并后按固定频率通过 ADB 发给平板。太高会在无线 ADB 上排队造成卡顿；
              推荐 125Hz，觉得不够跟手可试 250Hz，网络较差可用 60Hz；0 表示每次硬件事件都立即发送
            </div>
            <div style="margin-top: 10px; max-width: 280px">
              <select v-model.number="app.profile.mouse_hz" class="select">
                <option :value="60">60Hz（省带宽 / 弱网）</option>
                <option :value="125">125Hz（推荐，平滑）</option>
                <option :value="250">250Hz（更快响应）</option>
                <option :value="500">500Hz（高刷鼠标）</option>
                <option :value="0">原始（不合并，每事件立即发送）</option>
              </select>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="row-main">
            <div class="row-title">鼠标到达屏幕边缘自动切换</div>
            <div class="row-desc">电脑模式下，把鼠标移到指定显示器边缘并继续向外推，就自动进入平板模式（需要 XWayland 的 xrandr）</div>
          </div>
          <div class="row-side">
            <Switch
              :model-value="!!app.profile.edge_monitor"
              @update:model-value="(v) => (app.profile.edge_monitor = v ? (monitorNames[0] || '') : null)"
            />
          </div>
        </div>
        <div v-if="app.profile.edge_monitor" class="row">
          <div class="row-main" style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
            <div class="field">
              <label>显示器</label>
              <select v-model="app.profile.edge_monitor" class="select">
                <option v-for="m in app.monitors" :key="m.name" :value="m.name">{{ m.label }}</option>
                <option v-if="app.profile.edge_monitor && !monitorNames.includes(app.profile.edge_monitor)" :value="app.profile.edge_monitor">{{ app.profile.edge_monitor }}（当前）</option>
              </select>
              <span v-if="!app.monitors.length" class="hint">未发现 XWayland 显示器；边缘穿越可能不可用</span>
            </div>
            <div class="field">
              <label>触发边缘</label>
              <Segmented v-model="app.profile.edge_side" :options="sideOptions" fill />
            </div>
          </div>
        </div>
      </motion.div>

      <div class="section-label">设备探测</div>
      <motion.div class="card" v-bind="rowEnter(2)">
        <div class="row">
          <div class="row-main">
            <div class="row-title">启动时探测键鼠活动的时长</div>
            <div class="row-desc">启动时被动读取所有输入设备，探测多久没有活动就回退到全部候选设备；0 表示不探测</div>
          </div>
          <div class="row-side">
            <input v-model.number="app.profile.probe_seconds" class="input input--mono" type="number" min="0" max="10" step="0.5" style="width: 88px; text-align: right" />
            <span class="muted">秒</span>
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
