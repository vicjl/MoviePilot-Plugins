import {defineComponent, h, inject, resolveDynamicComponent} from 'vue';
import {siteActionsKey} from './siteActions.js';
import ApiSiteManager from './ApiSiteManager.vue';
import PanelBody from './PanelBody.js';
import AnalysisTable from './AnalysisTable.js';
import MemberDetails from './MemberDetails.js';
import AnimatedIcon from './AnimatedIcon.js';

const progressColors = new Map([
  ['blue', '#2196f3'], ['green', '#4caf50'], ['indigo', '#5c6bc0'], ['deep-purple', '#7e57c2'],
]);

/** Preserve the plugin's native Vuetify JSON tree and let Vue patch changes. */
const JsonRender = defineComponent({
  name: 'NexusJsonRender',
  props: {node: {type: Object, required: true}, api: {type: [Object, Function], default: null}, retainContent: Boolean},
  emits: ['action'],
  setup(props, {emit}) {
    const actions = inject(siteActionsKey, null);
    const forwardAction = () => emit('action');
    let opened = false;
    return () => {
      const node = props.node;
      if (!node?.component) return null;
      if (node.component === 'NexusApiSiteManager') return actions && h(ApiSiteManager, {
        sites: actions.apiSites.value, savePolicy: actions.saveApiSitePolicy, onOpen: actions.refreshApiSites,
      });
      if (node.component === 'NexusMemberDetails') return h(MemberDetails, node.props);
      if (node.component === 'VTable' && String(node.props?.class || '').includes('analysis-table')) {
        return h(AnalysisTable, {node, api: props.api, retainContent: props.retainContent, onAction: forwardAction});
      }
      const bindings = {...node.props};
      const iconKind = bindings['data-nexus-stat-icon'] || bindings['data-nexus-heading-icon'];
      if (node.component === 'span' && iconKind && bindings['data-nexus-icon-role'] === iconKind) {
        // Current dashboards can pause offscreen artwork. Older clients render the supplied SVG.
        return h(AnimatedIcon, {kind: iconKind, style: bindings.style});
      }
      if (node.component === 'VIcon' && iconKind) {
        return h(AnimatedIcon, {
          kind: iconKind, color: bindings.color, icon: bindings.icon || node.text, class: bindings.class,
          start: bindings.start, size: bindings['data-nexus-heading-icon'] && bindings.size,
        });
      }
      if (node.component === 'VChip' && String(bindings.class || '').includes('analysis-filter-chip')) {
        const type = bindings['data-type'], value = bindings['data-val'], color = bindings['data-org-color'] || 'primary';
        const state = window.NexusAnalysis?.state, selected = state?.activeFilters[type], all = state?.allOptions[type];
        const active = selected ? value === 'ALL' ? selected.length > 0 && selected.length === all.length : selected.includes(value) : true;
        return h('button', {type: 'button', class: ['v-chip v-chip--density-default v-chip--size-small', bindings.class,
          active ? `v-chip--variant-flat bg-${color} text-white` : 'v-chip--variant-outlined text-grey'], style: bindings.style,
          'data-type': type, 'data-val': value, 'data-org-color': color, 'aria-pressed': String(active),
          onClick: () => window.NexusAnalysis?.toggleFilter(type, value)}, [h('span', {class: 'v-chip__content'}, String(node.text || ''))]);
      }
      if (node.component === 'VProgressLinear' && !node.events && Object.keys(bindings).every(key =>
        ['model-value', 'color', 'height', 'rounded', 'class', 'style', 'aria-label'].includes(key))) {
        const number = Number(bindings['model-value']);
        if (Number.isFinite(number)) {
          const value = Math.max(0, Math.min(100, number));
          const color = bindings.color || 'primary';
          const fill = progressColors.get(color) ?? (CSS.supports('color', color) ? color :
            `rgb(var(--v-theme-${color}, var(--v-theme-primary, 33, 150, 243)))`);
          return h('div', {
            class: ['nexus-static-progress', bindings.class], role: 'progressbar',
            'aria-label': bindings['aria-label'], 'aria-valuenow': value, 'aria-valuemin': 0, 'aria-valuemax': 100,
            style: [bindings.style, {
              height: `${bindings.height || 4}px`, borderRadius: bindings.rounded ? '999px' : '0',
              '--nexus-progress-color': fill,
            }],
          }, [
            h('div', {class: 'nexus-static-progress-fill', style: {
              width: `${value}%`, minWidth: value > 0 ? '2px' : undefined,
            }}),
          ]);
        }
      }
      if (node.component === 'VExpansionPanelTitle') bindings.static = true;
      const section = bindings['data-nexus-section'];
      if (actions && section && node.component === 'VExpansionPanels') {
        bindings.modelValue = actions.panels.get(section) ?? bindings['model-value'];
        opened ||= Array.isArray(bindings.modelValue) ? bindings.modelValue.length > 0 : bindings.modelValue != null;
        delete bindings['model-value'];
        bindings['onUpdate:modelValue'] = value => actions.panels.set(section, value);
      }
      // Keep an opened category alive. Rebuilding all of its Vuetify cards on
      // every expansion is expensive; unopened categories remain lazy.
      const retainContent = props.retainContent || opened;
      if (node.component === 'VExpansionPanelText' && retainContent) bindings.eager = true;
      if (/\bnexus-(?:stat|overview)-value\b/.test(String(bindings.class || ''))) {
        const textOf = item => String(item.text ?? '') + (item.content || []).map(textOf).join('');
        const width = [...textOf(node)].reduce((sum, char) => sum + (/[^\x00-\x7f]/.test(char) ? 1 : .66), .8);
        bindings.style = [bindings.style, {'--nexus-number-width': Math.max(1, width)}];
      }
      const site = bindings['data-nexus-site'];
      const action = bindings['data-nexus-action'];
      if (actions && site && action) {
        delete bindings.onclick;
        const pending = actions.busy.get(site);
        bindings.disabled = !!pending || !!bindings.disabled;
        bindings['aria-busy'] = String(pending === action);
        bindings.class = [bindings.class, 'nexus-action', {'nexus-action--busy': pending === action}];
        bindings.onClick = () => actions.perform(action, site, bindings['data-nexus-id']);
      }
      if (actions && bindings['data-nexus-card']) {
        const refreshing = actions.busy.get(bindings['data-nexus-card']) === 'refresh';
        bindings.class = [bindings.class, {'nexus-site--refreshing': refreshing}];
        bindings['aria-busy'] = String(refreshing);
      }
      // Analysis options are generated in this bootstrap; remount only when they change.
      if (node.component === 'img' && bindings.onerror) bindings.key = bindings.onerror;
      for (const [event, action] of Object.entries(node.events || {})) {
        bindings['on' + event[0].toUpperCase() + event.slice(1)] = async () => {
          try {
            const api = props.api || window.MoviePilotAPI;
            await api[action.method.toLowerCase()](action.api, action.params || {}, {feedback: 'silent'});
            emit('action');
          } catch (_) { /* Host authentication and feedback remain authoritative. */ }
        };
      }
      if (node.html) bindings.innerHTML = node.html;
      const component = node.component === 'VExpansionPanelText' ? PanelBody : resolveDynamicComponent(node.component);
      const content = () => node.html ? [] : [
        ...(node.text !== undefined ? [String(node.text)] : []),
        ...(node.content || []).map((child, index) => h(JsonRender, {
          node: child, api: props.api, key: child.props?.['data-nexus-key'] || child.props?.id || index,
          retainContent, onAction: forwardAction,
        })),
      ];
      return h(component, bindings, typeof component === 'string' ? content() : {default: content});
    };
  },
});

export default JsonRender;
