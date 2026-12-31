<script setup>
import { onBeforeUnmount, onMounted } from "vue";
import { motion } from "motion-v";
import { X } from "lucide-vue-next";
import { dialogHidden, dialogShown, dialogTransition } from "@/lib/motion";

const props = defineProps({ title: { type: String, default: "" }, width: { type: String, default: "520px" } });
const emit = defineEmits(["close"]);

function onKey(e) {
  if (e.key === "Escape") emit("close");
}
onMounted(() => window.addEventListener("keydown", onKey));
onBeforeUnmount(() => window.removeEventListener("keydown", onKey));
</script>

<template>
  <Teleport to="body">
    <div class="modal-mask" @mousedown.self="emit('close')">
      <motion.div
        class="modal"
        :style="{ width: `min(${props.width}, 100%)` }"
        :initial="dialogHidden"
        :animate="dialogShown"
        :transition="dialogTransition"
      >
        <div class="modal-head">
          <h3>{{ title }}</h3>
          <span style="flex:1" />
          <button class="icon-btn" type="button" title="关闭" @click="emit('close')">
            <X :size="15" />
          </button>
        </div>
        <div class="modal-body"><slot /></div>
        <div class="modal-foot"><slot name="foot" /></div>
      </motion.div>
    </div>
  </Teleport>
</template>
