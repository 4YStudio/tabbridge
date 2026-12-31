<script setup>
import { AnimatePresence, motion } from "motion-v";
import { CheckCircle2, Info, XCircle } from "lucide-vue-next";
import { app, dismissToast } from "@/store/app";
import { toastHidden, toastShown, toastTransition } from "@/lib/motion";
</script>

<template>
  <div class="toasts">
    <AnimatePresence>
      <motion.div
        v-for="t in app.toasts"
        :key="t.id"
        class="toast"
        :class="t.kind"
        :initial="toastHidden"
        :animate="toastShown"
        :exit="{ opacity: 0, y: 8, scale: 0.96, transition: { duration: 0.12 } }"
        :transition="toastTransition"
        @click="dismissToast(t.id)"
      >
        <CheckCircle2 v-if="t.kind === 'success'" class="t-ico" :size="15" />
        <XCircle v-else-if="t.kind === 'error'" class="t-ico" :size="15" />
        <Info v-else class="t-ico" :size="15" />
        <span style="white-space: pre-wrap">{{ t.message }}</span>
      </motion.div>
    </AnimatePresence>
  </div>
</template>
