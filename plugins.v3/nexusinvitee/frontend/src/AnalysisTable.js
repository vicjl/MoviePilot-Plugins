import {computed, defineComponent, h, inject, nextTick, onBeforeUnmount, onMounted, ref, resolveDynamicComponent, watch} from 'vue';
import JsonRender from './JsonRender.js';
import AnalysisRow from './AnalysisRow.js';
import {exportMembers} from './csv.js';
import {memberStoreKey} from './memberStore.js';

/** Filter and sort the complete dataset, but mount only the current page. */
export default defineComponent({
  name: 'NexusAnalysisTable',
  props: {node: Object, api: [Object, Function], retainContent: Boolean},
  emits: ['action'],
  setup(props, {emit}) {
    const page = ref(1), revision = ref(0);
    const store = inject(memberStoreKey, ref({}));
    let signature = '', previous;
    const rows = computed(() => props.node.content?.find(child => child.component === 'tbody')?.content || []);
    const text = node => String(node?.text ?? '') + (node?.content || []).map(text).join('');
    const index = computed(() => rows.value.filter(row => String(row.props?.class || '').includes('analysis-row')).map(row => ({
      row, status: row.props['data-status'], search: String(row.props['data-search'] || '').toLowerCase(),
      sites: row.props['data-nexus-sites'] || String(row.props['data-sites']).split(','),
      order: Number(row.props['data-idx']), weight: Number(row.props['data-weight']),
      keys: [],
    })));
    const sortKey = (entry, column) => entry.keys[column] ??= text(entry.row.content?.[column]).trim().toLowerCase();
    const filtered = computed(() => {
      revision.value;
      const state = window.NexusAnalysis?.state;
      const search = (document.getElementById('analysis-search-input')?.value || '').toLowerCase();
      const selected = index.value.filter(entry => (!search || entry.search.includes(search)) &&
        (!state || state.activeFilters.status.includes(entry.status)) &&
        (!state || entry.sites.some(site => state.activeFilters.sites.includes(site))));
      const sort = state?.sort;
      selected.sort((a, b) => {
        if (!sort?.dir) return a.order - b.order;
        const aValue = sort.col === 4 ? a.weight : sortKey(a, sort.col);
        const bValue = sort.col === 4 ? b.weight : sortKey(b, sort.col);
        return (aValue < bValue ? -1 : aValue > bValue ? 1 : 0) * (sort.dir === 1 ? 1 : -1);
      });
      return selected;
    });
    const pageSize = 50;
    const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)));
    const canExport = computed(() => {
      const sites = window.NexusAnalysis?.state?.activeFilters.sites;
      return filtered.value.some(entry => (entry.row.props['data-nexus-member-keys'] || []).some(key =>
        store.value[key] && (!sites || sites.includes(store.value[key].site_name))));
    });
    function exportFiltered() {
      const sites = window.NexusAnalysis?.state?.activeFilters.sites;
      const labels = {banned: '封禁', inactive: '未启用', multi_user: '同邮箱多用户', multi_email: '多邮箱', normal: '正常'};
      const members = filtered.value.flatMap(entry => (entry.row.props['data-nexus-member-keys'] || []).map(key => store.value[key]).filter(Boolean)
        .filter(member => !sites || sites.includes(member.site_name)).map(member => ({...member, group_status: labels[entry.status] || entry.status})));
      exportMembers(members, '后宫筛选结果', true);
    }
    function update(state, force = false) {
      const next = JSON.stringify([state?.activeFilters, state?.sort, document.getElementById('analysis-search-input')?.value || '']);
      if (next !== signature) { signature = next; page.value = 1; }
      else if (!force) return;
      revision.value++;
      if (page.value > pages.value) page.value = pages.value;
    }
    const adapter = {render: update};
    watch(() => props.node, () => { update(window.NexusAnalysis?.state, true); }, {flush: 'post'});
    onMounted(() => {
      previous = window.NexusAnalysisView; window.NexusAnalysisView = adapter;
      nextTick(() => { if (window.NexusAnalysis?.viewVersion === 3) { window.NexusAnalysis._chipSignature = null; window.NexusAnalysis.render(); } else update(undefined, true); });
    });
    onBeforeUnmount(() => { if (window.NexusAnalysisView === adapter) window.NexusAnalysisView = previous; });
    const forward = () => emit('action');
    return () => {
      const current = Math.min(page.value, pages.value);
      const visible = filtered.value.slice((current - 1) * pageSize, current * pageSize);
      const empty = rows.value.find(row => row.props?.id === 'analysis-empty-row');
      return h('div', {class: 'nexus-paged-analysis'}, [
        h('div', {class: 'nexus-analysis-toolbar'}, [h(resolveDynamicComponent('VBtn'), {
          size: 'small', variant: 'text', prependIcon: 'mdi-download', disabled: !canExport.value,
          'aria-label': '导出筛选结果 CSV', onClick: exportFiltered,
        }, {default: () => '导出筛选结果 CSV'})]),
        h(resolveDynamicComponent('VTable'), props.node.props, {default: () => [
          ...props.node.content.filter(child => child.component !== 'tbody').map((child, index) => h(JsonRender, {node: child, api: props.api, key: index, onAction: forward})),
          h('tbody', visible.length ? visible.map(entry => h(AnalysisRow, {node: entry.row, key: entry.order})) :
            empty ? [h(JsonRender, {node: {...empty, props: {...empty.props, style: ''}}, api: props.api})] : []),
        ]}),
        h('nav', {class: 'nexus-analysis-pages', 'aria-label': '后宫筛选分页'}, [
          h('span', {role: 'status'}, `匹配 ${filtered.value.length} 人 · 第 ${current} / ${pages.value} 页`),
          h(resolveDynamicComponent('VBtn'), {size: 'small', variant: 'text', disabled: current <= 1, onClick: () => { page.value = current - 1; }}, {default: () => '上一页'}),
          h(resolveDynamicComponent('VBtn'), {size: 'small', variant: 'text', disabled: current >= pages.value, onClick: () => { page.value = current + 1; }}, {default: () => '下一页'}),
        ]),
      ]);
    };
  },
});
