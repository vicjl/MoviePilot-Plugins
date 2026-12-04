<script setup>
import {shallowRef, ref, provide, onMounted, onBeforeUnmount} from 'vue';
import JsonRender from './JsonRender.js';
import {hostProps, clientFor, payload, pluginPath, subscribe} from './api.js';
import {createIconMotion, iconMotionKey} from './iconMotion.js';
const props = defineProps({...hostProps, config: {type: Object, default: () => ({})}});
const nodes = shallowRef([]), attributes = shallowRef({}), error = ref('');
const root = ref(null);
const iconMotion = createIconMotion(root);
provide(iconMotionKey, iconMotion);
let api, stop, disposed = false, loading = false, queued = false;
async function load() {
  if (disposed) return;
  if (loading) { queued = true; return; }
  loading = true;
  try {
    const result = payload(await api.get(pluginPath(props, 'live_dashboard'), {feedback: 'silent'}));
    if (!disposed) { nodes.value = result.dashboard?.[2] || []; attributes.value = result.dashboard?.[1] || {}; error.value = ''; }
  } catch (failure) { if (!disposed) error.value = failure.message; }
  finally { loading = false; if (queued && !disposed) { queued = false; load(); } }
}
onMounted(async () => {
  iconMotion.start();
  iconMotion.activate();
  api = clientFor(props);
  await load();
  if (!disposed) stop = subscribe(api, pluginPath(props, 'live_events'), load);
});
onBeforeUnmount(() => { disposed = true; stop?.(); iconMotion.stop(); });
</script>
<template>
  <v-card v-bind="attributes">
    <div ref="root" class="nexus-metrics-root">
      <v-alert v-if="error" type="error" variant="tonal">{{ error }}</v-alert>
      <JsonRender v-for="(node,index) in nodes" :key="node.props?.['data-nexus-key'] || index" :node="node" :api="api" @action="load" />
    </div>
  </v-card>
</template>
