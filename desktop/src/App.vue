<script setup>
import { computed, onMounted } from "vue";
import { motion } from "motion-v";
import { LoaderCircle, RefreshCw, TriangleAlert } from "lucide-vue-next";
import Sidebar from "@/components/Sidebar.vue";
import TitleBar from "@/components/TitleBar.vue";
import Toasts from "@/components/Toasts.vue";
import HomeView from "@/views/HomeView.vue";
import WizardView from "@/views/WizardView.vue";
import ConnectionView from "@/views/ConnectionView.vue";
import FeaturesView from "@/views/FeaturesView.vue";
import SwitchingView from "@/views/SwitchingView.vue";
import LogsView from "@/views/LogsView.vue";
import { app, bootstrap } from "@/store/app";
import { viewHidden, viewShown, viewTransition } from "@/lib/motion";

const views = {
  home: HomeView,
  wizard: WizardView,
  connection: ConnectionView,
  features: FeaturesView,
  switching: SwitchingView,
  logs: LogsView,
};
const current = computed(() => views[app.view] || HomeView);

onMounted(() => {
  bootstrap();
});
</script>

<template>
  <div class="shell">
    <Sidebar />
    <div class="main">
      <TitleBar />
      <div class="stage">
        <div v-if="app.booting" class="boot">
          <div class="boot-card">
            <img src="/icon.png" alt="" />
            <div style="font-weight: 600; color: var(--text); font-size: 14px">TabBridge</div>
            <div class="row-inline"><LoaderCircle :size="14" class="spin" /> 正在读取配置与连接状态…</div>
          </div>
        </div>
        <div v-else-if="app.bootError" class="boot">
          <div class="boot-card">
            <TriangleAlert :size="28" style="color: var(--st-err)" />
            <b style="color: var(--text)">初始化失败</b>
            <div class="banner banner--error" style="text-align: left; white-space: pre-wrap">{{ app.bootError }}</div>
            <button class="btn btn--solid btn--sm" type="button" @click="app.bootError = ''; app.booting = true; bootstrap()">
              <RefreshCw :size="13" /> 重试
            </button>
          </div>
        </div>
        <motion.div
          v-else
          :key="app.view"
          class="stage-view"
          :initial="viewHidden"
          :animate="viewShown"
          :transition="viewTransition"
        >
          <component :is="current" />
        </motion.div>
      </div>
    </div>
    <Toasts />
  </div>
</template>
