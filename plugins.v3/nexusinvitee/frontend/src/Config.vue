<script setup>
import {reactive, shallowRef, ref, onMounted} from 'vue';
import FormRender from './FormRender.js';
import {hostProps, clientFor, payload, pluginPath} from './api.js';

const props = defineProps({...hostProps, initialConfig: {type: Object, default: () => ({})}});
const emit = defineEmits(['save', 'switch', 'close']);
const model = reactive({}), nodes = shallowRef([]), error = ref('');
onMounted(async () => {
  try {
    const result = payload(await clientFor(props).get(pluginPath(props, 'live_form'), {feedback: 'silent'}));
    Object.assign(model, result.config, props.initialConfig);
    nodes.value = result.conf;
  } catch (failure) { error.value = failure.message || '读取配置失败'; }
});
function save() { emit('save', JSON.parse(JSON.stringify(model))); }
</script>
<template>
  <div id="nexus-config-root">
    <header class="nexus-config-header">
      <h2>后宫管理系统配置</h2>
      <div class="nexus-config-tools">
        <v-btn class="nexus-config-back" variant="tonal" color="primary" prepend-icon="mdi-arrow-left" @click="emit('switch')">
          返回数据页
        </v-btn>
        <v-btn class="nexus-config-close" icon="mdi-close" variant="text" aria-label="关闭" @click="emit('close')" />
      </div>
    </header>
    <v-card-text><v-alert v-if="error" type="error" variant="tonal">{{ error }}</v-alert><FormRender v-for="(node,index) in nodes" :key="index" :config="node" :model="model" /></v-card-text>
    <v-card-actions><v-spacer /><v-btn variant="text" @click="emit('close')">取消</v-btn><v-btn color="primary" variant="flat" :disabled="!nodes.length || !!error" @click="save">保存</v-btn></v-card-actions>
  </div>
</template>

<style>
#nexus-config-root .nexus-config-header {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  background: rgb(var(--v-theme-surface));
  border-bottom: 1px solid rgba(var(--v-border-color), .13);
}
#nexus-config-root h2 { margin: 0; min-width: 0; font-size: 1.125rem; line-height: 1.5; font-weight: 700; }
#nexus-config-root .nexus-config-tools { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
#nexus-config-root .nexus-config-back { min-height: 44px; padding-inline: 10px; font-size: .8125rem; }
#nexus-config-root .nexus-config-close { width: 44px; height: 44px; }
@media (max-width: 600px) {
  #nexus-config-root .nexus-config-header { gap: 6px; padding: 10px 12px; }
  #nexus-config-root h2 { font-size: 1rem; }
}
</style>
