<script setup>
defineProps({ title: String, subtitle: String });
</script>

<template>
  <div class="view-head">
    <div>
      <h1>{{ title }}</h1>
      <p v-if="subtitle">{{ subtitle }}</p>
    </div>
    <div class="actions"><slot /></div>
  </div>
</template>
