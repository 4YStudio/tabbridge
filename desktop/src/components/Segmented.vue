<script setup>
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { slideTo } from "@/lib/motion";

const props = defineProps({
  modelValue: [String, Number],
  options: { type: Array, default: () => [] },
  fill: Boolean,
  disabled: Boolean,
});
const emit = defineEmits(["update:modelValue"]);
const thumb = ref(null);
const index = computed(() => Math.max(0, props.options.findIndex((o) => o.value === props.modelValue)));
const thumbWidth = computed(
  () => `calc((100% - 6px) / ${Math.max(1, props.options.length)})`,
);

onMounted(async () => {
  await nextTick();
  if (thumb.value) thumb.value.style.transform = `translateX(${index.value * 100}%)`;
});
watch(index, (next, prev) => {
  slideTo(thumb.value, `translateX(${prev * 100}%)`, `translateX(${next * 100}%)`, 0.26);
});
</script>

<template>
  <div class="seg" :class="{ 'seg--fill': fill }" role="tablist">
    <span v-if="options.length" ref="thumb" class="seg-thumb" :style="{ width: thumbWidth }" />
    <button
      v-for="opt in options"
      :key="String(opt.value)"
      type="button"
      role="tab"
      :aria-selected="opt.value === modelValue"
      :class="{ active: opt.value === modelValue }"
      :disabled="disabled"
      @click="emit('update:modelValue', opt.value)"
    >
      <component :is="opt.icon" v-if="opt.icon" :size="13" :stroke-width="1.8" />
      <span>{{ opt.label }}</span>
    </button>
  </div>
</template>
