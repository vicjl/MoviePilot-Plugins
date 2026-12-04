<script setup>
import {ref, shallowRef, computed, provide, onMounted, onBeforeUnmount, nextTick} from 'vue';
import JsonRender from './JsonRender.js';
import {hostProps, clientFor, payload, pluginPath, subscribe} from './api.js';
import {createCardMotion} from './motion.js';
import {createIconMotion, iconMotionKey} from './iconMotion.js';
import {createSiteActions, siteActionsKey} from './siteActions.js';
import {createMemberFocus, memberFocusKey} from './memberFocus.js';
import {memberStoreKey} from './memberStore.js';
import '../../assets/overview.css';
import './page.css';
import {version as uiVersion} from '../package.json';

const props = defineProps(hostProps);
const emit = defineEmits(['switch', 'close']);
const root = ref(null), nodes = shallowRef([]), error = ref(''), connection = ref('connecting');
const members = shallowRef({});
const apiSites = shallowRef([]);
provide(memberStoreKey, members);
const ready = ref(false), syncing = ref(false), feedback = ref(null), showFeedback = ref(false);
const running = ref(false), submitting = ref(false), updatedAt = ref('尚未全量运行');
let manualRun = false;
const connectionLabel = computed(() => connection.value === 'connected' ? '实时同步' : connection.value === 'disconnected' ? '连接重试中' : '正在连接');
let api, revision, stopStream, debounce, stopped = false, loading = null, queued = false;
let pending = 0, deferred = null, observer, flushFrame;
let apiPolicySequence = 0;
const motion = createCardMotion(root);
const iconMotion = createIconMotion(root);
provide(iconMotionKey, iconMotion);
const previousClient = window.NexusApiClient;
const previousLive = window.NexusLive;

function editing() {
  const el = root.value;
  if (!el) return false;
  const outer = el.closest('.v-dialog.v-overlay--active');
  const overlays = document.querySelectorAll('.v-dialog.v-overlay--active');
  const active = document.activeElement;
  return pending > 0 || window.NexusImport?.loading || el.querySelector('[data-nexus-motion]') || document.querySelector('[data-nexus-dialog-motion]') || overlays.length > (outer ? 1 : 0) ||
    (el.contains(active) && active.matches('input,textarea,select,[contenteditable="true"]'));
}

function sectionTitle(el) { return el.querySelector('h3')?.textContent.trim() || el.textContent.trim(); }
function containsCard(node, site) {
  const card = node.props?.['data-nexus-card'];
  return card != null ? card === site : node.content?.some(child => containsCard(child, site));
}
function revealTarget(target) {
  if (!target || target.action === 'refresh') return;
  const match = nodes.value.find(node => node.props?.['data-nexus-section'] && containsCard(node, target.site));
  if (match) actions.panels.set(match.props['data-nexus-section'], [0]);
}
async function apply(snapshot, target = null) {
  if (stopped) return;
  applyRuntime(snapshot);
  if (snapshot.revision === revision) { await nextTick(); if (!stopped) revealTarget(target); return; }
  if (editing()) {
    deferred = {snapshot, target};
    if (!observer) {
      observer = new MutationObserver(scheduleFlush);
      // Only watch while a snapshot is waiting. Dialogs may teleport into
      // different overlay containers, so observe their common ancestor.
      observer.observe(document.body, {attributes: true, attributeFilter: ['class', 'data-nexus-motion', 'data-nexus-dialog-motion'], childList: true, subtree: true});
    }
    return;
  }
  deferred = null;
  observer?.disconnect(); observer = null;
  const el = root.value;
  const before = ready.value ? motion.capture() : null;
  const search = el.querySelector('#analysis-search-input')?.value || '';
  const sections = [...el.querySelectorAll('.v-expansion-panel-title')].filter(item => !item.closest('[data-nexus-section]')).map(item => ({name: sectionTitle(item), open: item.getAttribute('aria-expanded') === 'true'}));
  const active = document.activeElement;
  const focused = el.contains(active) && active.dataset.nexusAction ? {site: active.dataset.nexusSite, action: active.dataset.nexusAction} : null;
  const scroll = [];
  for (let parent = el; parent; parent = parent.parentElement) if (parent.scrollHeight > parent.clientHeight) scroll.push([parent, parent.scrollTop, parent.scrollLeft]);
  members.value = snapshot.members || {};
  nodes.value = snapshot.page;
  revision = snapshot.revision;
  await nextTick();
  if (stopped) return;
  const titles = [...el.querySelectorAll('.v-expansion-panel-title')];
  sections.forEach(section => {
    const title = titles.find(item => sectionTitle(item) === section.name);
    if (title && (title.getAttribute('aria-expanded') === 'true') !== section.open) title.click();
  });
  revealTarget(target);
  await nextTick();
  if (stopped) return;
  const input = el.querySelector('#analysis-search-input');
  if (input) input.value = search;
  // The hidden bootstrap runs on an image error event, after this tick.
  // Never call a previous release's global callbacks while it takes over.
  const analysis = window.NexusAnalysis?.viewVersion === 3 ? window.NexusAnalysis : null;
  analysis?.render();
  const sort = analysis?.state.sort;
  const header = sort && [...el.querySelectorAll('.analysis-sort-th')].find(item => item.getAttribute('onclick')?.includes('sort(' + sort.col + ','));
  if (header && sort.dir) { sort.dir = (sort.dir + 2) % 3; analysis.sort(sort.col, header); }
  if (focused && !active.isConnected) {
    [...el.querySelectorAll('[data-nexus-action]')].find(item => item.dataset.nexusSite === focused.site && item.dataset.nexusAction === focused.action)?.focus({preventScroll: true});
  }
  scroll.forEach(([parent, top, left]) => { if (parent.isConnected) { parent.scrollTop = top; parent.scrollLeft = left; } });
  if (ready.value) motion.update(before);
  ready.value = true;
  iconMotion.activate();
}

async function refresh(target = null) {
  if (stopped) return;
  if (loading) {
    queued = true;
    await loading;
    if (stopped) return;
    if (target) return refresh(target);
    return;
  }
  syncing.value = true;
  const task = (async () => {
    try {
      const focusSequence = memberFocus.sequence;
      const policySequence = apiPolicySequence;
      // SSE ready/reconnect events close the snapshot/stream race. Check the
      // tiny revision first instead of reparsing a multi-megabyte page twice.
      if (ready.value && !target) {
        const state = payload(await api.get(pluginPath(props, 'live_state'), {feedback: 'silent'}));
        memberFocus.sync(state?.focused_users, focusSequence);
        syncApiSites(state, policySequence);
        applyRuntime(state);
        if (state?.revision === (deferred?.snapshot.revision || revision)) { error.value = ''; return; }
      }
      const snapshot = payload(await api.get(pluginPath(props, 'live_snapshot'), {feedback: 'silent'}));
      if (!snapshot || !Array.isArray(snapshot.page) || typeof snapshot.revision !== 'string') throw new Error('页面数据格式不正确');
      // Update stars even when a dialog is keeping the page snapshot deferred.
      memberFocus.sync(snapshot.focused_users, focusSequence);
      syncApiSites(snapshot, policySequence);
      await apply(snapshot, target);
      error.value = '';
    } catch (failure) { if (!stopped) error.value = failure.message || '读取数据失败'; }
  })();
  loading = task;
  try { await task; }
  finally {
    if (loading === task) loading = null;
    syncing.value = false;
    if (queued) { queued = false; requestRefresh(); }
  }
}

function requestRefresh() { clearTimeout(debounce); if (!stopped) debounce = setTimeout(() => refresh(), 80); }
function flush() { if (deferred && !editing()) { const {snapshot, target} = deferred; apply(snapshot, target); } }
function scheduleFlush() { if (deferred && !flushFrame) flushFrame = requestAnimationFrame(() => { flushFrame = null; flush(); }); }
function mutation(active) {
  pending = Math.max(0, pending + (active ? 1 : -1));
  if (!active) { requestRefresh(); flush(); }
}
function syncApiSites(state, sequence) {
  if (!stopped && sequence === apiPolicySequence && Array.isArray(state?.api_sites)) apiSites.value = state.api_sites;
}
async function saveApiSitePolicy(key, forced) {
  const body = {key, forced};
  if (forced) body.confirmed = true;
  mutation(true);
  try {
    const state = payload(await api.post(pluginPath(props, 'update_api_site_policy'), body, {feedback: 'silent'}));
    if (!Array.isArray(state?.api_sites)) throw new Error('站点解析状态响应无效，请重新打开管理列表。');
    syncApiSites(state, ++apiPolicySequence);
    if (!stopped) notify(forced ? '强制解析已开启，将在下次刷新时生效。' : '已恢复跳过解析。');
  } finally {
    mutation(false);
  }
}
const facade = {mutation, notify};
function notify(message, type = 'success', detail = '') { feedback.value = {message, type, detail}; showFeedback.value = true; }
function applyRuntime(state) {
  if (stopped) return;
  running.value = !!state?.refreshing;
  if (state?.updated_at) updatedAt.value = state.updated_at;
  if (manualRun && !running.value && state?.run_message) {
    manualRun = false; notify(state.run_message, state.run_failed ? 'error' : 'success');
  }
}
async function runOnce() {
  if (submitting.value || running.value || !ready.value) return;
  submitting.value = true;
  try {
    payload(await api.post(pluginPath(props, 'run_once'), {}, {feedback: 'silent'}));
    if (stopped) return;
    manualRun = true; notify('已提交全量运行，将遵循当前跳过和排除设置');
    await refresh();
  } catch (failure) { if (!stopped) { notify(failure.message || '任务提交失败，请重试', 'error'); requestRefresh(); } }
  finally { submitting.value = false; }
}
const actions = createSiteActions({props, root, client: () => api, mutation, synchronize: refresh, notify});
provide(siteActionsKey, {...actions, apiSites, saveApiSitePolicy, refreshApiSites: requestRefresh});
const memberFocus = createMemberFocus({props, client: () => api, mutation, notify});
provide(memberFocusKey, memberFocus);

onMounted(async () => {
  try {
    api = clientFor(props);
    window.NexusApiClient = api;
    window.NexusLive = facade;
    iconMotion.start();
    document.addEventListener('focusout', scheduleFlush);
    await refresh();
    if (!stopped) stopStream = subscribe(api, pluginPath(props, 'live_events'), requestRefresh, status => { connection.value = status; });
  } catch (failure) { error.value = failure.message; }
});
onBeforeUnmount(() => {
  stopped = true; clearTimeout(debounce); stopStream?.(); observer?.disconnect(); actions.stop(); memberFocus.stop(); motion.stop(); iconMotion.stop();
  cancelAnimationFrame(flushFrame);
  document.removeEventListener('focusout', scheduleFlush);
  if (window.NexusApiClient === api) window.NexusApiClient = previousClient;
  if (window.NexusLive === facade) window.NexusLive = previousLive;
});
</script>

<template>
  <div ref="root" id="nexus-live-root" class="nexus-ui nexus-metrics-root" :data-nexus-ui-version="uiVersion" :data-refreshing="running">
    <header class="nexus-page-header">
      <div class="nexus-page-heading"><h2>后宫管理系统</h2><p class="nexus-page-updated" :title="'全量刷新：' + updatedAt"><v-icon icon="mdi-clock-outline" size="13" /> 全量刷新：{{ updatedAt }}</p></div>
      <div class="nexus-page-tools">
        <span class="nexus-connection" :data-state="connection" role="status" :aria-label="connectionLabel" :title="syncing ? '正在同步最新缓存' : '后台缓存更新后自动同步，无需刷新页面'">
          <span class="nexus-connection-dot" aria-hidden="true" /><span class="nexus-connection-label">{{ connectionLabel }}</span>
        </span>
        <v-btn icon="mdi-play-circle-outline" variant="text" color="primary" aria-label="立即运行一次" title="按当前设置全量运行一次" :loading="submitting || running" :disabled="submitting || running || !ready" @click="runOnce" />
        <v-btn icon="mdi-cog-outline" variant="text" aria-label="打开设置" @click="emit('switch')" />
        <v-btn icon="mdi-close" variant="text" aria-label="关闭" @click="emit('close')" />
      </div>
    </header>
    <v-card-text class="nexus-page-content">
      <v-alert v-if="error" type="error" variant="tonal" class="mb-3">{{ error }}<v-btn variant="text" @click="requestRefresh">重试</v-btn></v-alert>
      <p v-if="connection === 'disconnected'" role="status" class="nexus-connection-help">实时连接已断开，正在重连；当前数据保留。</p>
      <v-skeleton-loader v-if="!ready && !error" type="heading, paragraph, card" aria-label="正在载入站点数据" />
      <JsonRender v-for="(node,index) in nodes" :key="node.props?.['data-nexus-key'] || node.props?.id || index" :node="node" :api="api" @action="requestRefresh" />
    </v-card-text>
    <v-snackbar v-model="showFeedback" location="bottom end" :timeout="4500" content-class="nexus-feedback" color="surface" :close-on-content-click="false">
      <div v-if="feedback" class="nexus-feedback-body" :data-type="feedback.type" role="status">
        <v-icon :icon="feedback.type === 'error' ? 'mdi-alert-circle-outline' : 'mdi-check-circle-outline'" :color="feedback.type === 'error' ? 'error' : 'success'" />
        <div><strong>{{ feedback.message }}</strong><span v-if="feedback.detail">{{ feedback.detail }}</span></div>
        <v-btn icon="mdi-close" size="small" variant="text" aria-label="关闭操作提示" @click="showFeedback = false" />
      </div>
    </v-snackbar>
  </div>
</template>
