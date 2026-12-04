import {defineComponent, h, resolveDynamicComponent} from 'vue';
import {MemberFocusButton} from './memberFocus.js';

/** Static data badges need no per-cell Vuetify component effects. */
export default defineComponent({
  name: 'NexusAnalysisRow',
  props: {node: Object},
  setup(props) {
    function render(node) {
      const data = {...node.props}, children = () => [
        ...(node.text === undefined ? [] : [String(node.text)]), ...(node.content || []).map(render),
      ];
      delete data['data-nexus-members'];
      delete data['data-nexus-member-keys']; delete data['data-nexus-sites'];
      if (node.component === 'VTooltip') return null;
      if (node.component === 'VIcon') {
        const icon = data.icon || node.text || '';
        return h('i', {class: ['v-icon notranslate mdi', icon, data.color && `text-${data.color}`, data.class], style: {fontSize: '20px'}, 'aria-hidden': 'true'});
      }
      if (node.component === 'VChip' && !data.onclick) {
        const variant = data.variant || 'tonal';
        return h('span', {class: ['v-chip v-chip--density-default v-chip--size-small', `v-chip--variant-${variant}`, data.color && `${variant === 'flat' ? 'bg' : 'text'}-${data.color}`, data.class], title: data.title}, [
          variant === 'tonal' ? h('span', {class: 'v-chip__underlay'}) : null,
          data['prepend-icon'] ? h('i', {class: ['v-icon notranslate mdi v-chip__prepend', data['prepend-icon']], 'aria-hidden': 'true'}) : null,
          h('span', {class: 'v-chip__content'}, children()),
        ]);
      }
      if (node.component === 'VBtn' && data['data-nexus-focus-user']) {
        return h(MemberFocusButton, {
          username: data['data-nexus-focus-user'], initiallyFocused: data['aria-pressed'] === 'true',
        });
      }
      const component = node.component.startsWith('V') ? resolveDynamicComponent(node.component) : node.component;
      return h(component, data, typeof component === 'string' ? children() : {default: children});
    }
    return () => render(props.node);
  },
});
