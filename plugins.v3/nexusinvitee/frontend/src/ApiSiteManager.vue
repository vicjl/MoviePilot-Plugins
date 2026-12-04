<script setup>
import {computed, nextTick, ref, watch} from 'vue';

const props = defineProps({sites: {type: Array, required: true}, savePolicy: {type: Function, required: true}});
const emit = defineEmits(['open']);
const open = ref(false);
const target = ref(null);
const busy = ref(false);
const error = ref('');
const list = ref(null);
const cancelButton = ref(null);
const forcedCount = computed(() => props.sites.filter(site => site.forced).length);

watch(open, value => {
  if (value) emit('open');
  else { target.value = null; error.value = ''; }
});

async function confirm(site) {
  target.value = site;
  error.value = '';
  await nextTick();
  cancelButton.value?.$el?.focus();
}

async function returnToList(key) {
  target.value = null;
  error.value = '';
  await nextTick();
  list.value?.querySelector(`[data-nexus-api-key="${key}"]`)?.focus();
}

async function save(site, forced) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    await props.savePolicy(site.key, forced);
  } catch (failure) {
    error.value = failure.message || '保存解析状态失败，请重试。';
    return;
  } finally {
    busy.value = false;
  }
  await returnToList(site.key);
}
</script>

<template>
  <div class="nexus-api-summary">
    <div class="nexus-api-counts" role="status">
      <span>API 站点 <strong>{{ sites.length }}</strong></span>
      <span>强制解析 <strong>{{ forcedCount }}</strong></span>
    </div>
    <v-dialog v-model="open" aria-labelledby="nexus-api-site-dialog-title" class="nexus-api-site-dialog" max-width="580" :persistent="busy" scrollable>
      <template #activator="{props: activate}">
        <v-btn v-bind="activate" variant="text" size="small" color="primary" aria-label="API 站点管理">管理</v-btn>
      </template>
      <v-card>
        <v-card-title id="nexus-api-site-dialog-title" class="nexus-api-dialog-title">
          {{ target ? `为 ${target.name} 开启强制解析` : 'API 站点管理' }}
        </v-card-title>
        <v-card-text class="nexus-api-dialog-body">
          <v-alert v-if="target" type="warning" variant="tonal" class="text-body-2">
            不建议对使用 API 取数的站点开启成员信息抓取。部分站点不推荐使用 Cookie 连接，请谨慎开启。
          </v-alert>
          <template v-else-if="sites.length">
            <p class="text-body-2 mb-3">API 站点默认跳过刷新。开启强制解析后，后续刷新会尝试读取邀请与成员信息。</p>
            <div ref="list" role="list" aria-label="API 站点">
              <div v-for="site in sites" :key="site.key || site.site_id" class="nexus-api-site-row" role="listitem">
                <span class="nexus-api-site-name">{{ site.name }}</span>
                <v-chip size="small" variant="tonal" :color="site.forced ? 'primary' : undefined">{{ site.forced ? '强制解析' : '跳过解析' }}</v-chip>
                <v-btn variant="text" size="small" color="primary" :disabled="busy || !site.key"
                  :aria-label="`${site.name}：${site.forced ? '恢复跳过' : '强制解析'}`" :data-nexus-api-key="site.key"
                  @click="site.forced ? save(site, false) : confirm(site)">{{ site.forced ? '恢复跳过' : '强制解析' }}</v-btn>
              </div>
            </div>
          </template>
          <p v-else class="text-body-2">当前 MoviePilot 未配置通过 API 获取用户数据的站点。</p>
          <v-alert v-if="error" type="error" variant="tonal" class="mt-3">{{ error }}</v-alert>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <template v-if="target">
            <v-btn ref="cancelButton" variant="text" :disabled="busy" @click="returnToList(target.key)">取消</v-btn>
            <v-btn variant="tonal" color="warning" :loading="busy" :disabled="busy" @click="save(target, true)">确认开启</v-btn>
          </template>
          <v-btn v-else variant="text" :disabled="busy" @click="open = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>
