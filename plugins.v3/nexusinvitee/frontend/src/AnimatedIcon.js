import {defineComponent, h, inject, resolveDynamicComponent} from 'vue';
import {iconMotionKey} from './iconMotion.js';
import catalog from '../../assets/stat-icons.json';

let sequence = 0;

/** Reserve the icon's space while the page schedules its drawing. */
export default defineComponent({
  name: 'NexusAnimatedIcon', inheritAttrs: false,
  props: {kind: String, color: String, icon: String, start: Boolean, size: String},
  setup(props, {attrs}) {
    const prefix = `nexus-symbol-${++sequence}-`;
    const motion = inject(iconMotionKey, null);
    const observe = ({el}) => motion?.observe(el);
    const unobserve = ({el}) => motion?.unobserve(el);
    return () => {
      const item = Object.prototype.hasOwnProperty.call(catalog.icons, props.kind) ? catalog.icons[props.kind] : null;
      if (!item) return h(resolveDynamicComponent('VIcon'), {
        ...attrs, color: props.color, start: props.start, size: props.size, icon: props.icon,
      });
      const rawColor = /^(?:#|rgb|hsl|var\()/.test(props.color || '');
      return h('span', {
        ...attrs,
        class: ['v-icon notranslate nexus-stat-symbol', {'v-icon--start': props.start},
          !rawColor && props.color && `text-${props.color}`, attrs.class],
        style: [attrs.style, rawColor ? {color: props.color} : null,
          props.size ? {'--nexus-icon-size': `${props.size}px`} : null],
        'aria-hidden': 'true', 'data-nexus-icon-role': props.kind,
        onVnodeMounted: observe, onVnodeUpdated: observe, onVnodeUnmounted: unobserve,
      }, [
        h('span', {class: 'nexus-symbol-motion'}),
        h('span', {class: 'nexus-symbol-static', innerHTML: item.static.replaceAll('__NEXUS_ICON__', prefix)}),
      ]);
    };
  },
});
