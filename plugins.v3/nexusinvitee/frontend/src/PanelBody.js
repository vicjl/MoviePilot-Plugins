import {computed, defineComponent, h, inject, onBeforeUnmount, onMounted, ref, resolveDynamicComponent, watch} from 'vue';
import {createPanelFocus} from './panelFocus.js';

// The same exported injection key used by Vuetify's panel title and body.
const panelKey = Symbol.for('vuetify:v-expansion-panel');
const ease = 'cubic-bezier(.4,0,.2,1)';
const running = new WeakMap();

function announceMotion(root, peers) {
  root?.dispatchEvent(new CustomEvent('nexus:panel-motion', {detail: {active: !!peers?.size}}));
}

function motionTargets(el) {
  const panel = el.parentElement, boundary = el.closest('.nexus-page-content');
  const following = [], clips = [panel];
  if (!boundary || !el.closest('#nexus-live-root')) return {following, clips};
  for (let node = panel; node && node !== boundary; node = node.parentElement) {
    if (node !== panel && /hidden|clip/.test(getComputedStyle(node).overflow)) clips.push(node);
    for (let next = node.nextElementSibling; next; next = next.nextElementSibling) {
      const rect = next.getBoundingClientRect();
      if (rect.height > 0 && !/^(fixed|absolute|sticky)$/.test(getComputedStyle(next).position)) following.push([next, rect.top]);
    }
  }
  return {following, clips};
}

function visibleHeight(el, state) {
  if (state?.mode !== 'composite') return el.getBoundingClientRect().height;
  const inset = getComputedStyle(state.panel).clipPath.match(/^inset\((.*?)(?:\s+round|\))/)?.[1];
  const values = inset?.trim().split(/\s+/).map(parseFloat);
  return values ? Math.max(0, state.full - (values[2] ?? values[0])) : state.from;
}

/** Own motion and retained layout instead of depending on host transition CSS. */
export default defineComponent({
  name: 'NexusPanelBody',
  inheritAttrs: false,
  props: {eager: Boolean},
  setup(props, {attrs, slots}) {
    const panel = inject(panelKey, null);
    if (!panel?.isSelected) {
      return () => h(resolveDynamicComponent('VExpansionPanelText'), {...attrs, eager: props.eager}, slots);
    }
    const open = computed(() => !!panel.isSelected.value);
    const booted = ref(open.value || props.eager);
    const body = ref(null);
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const active = new Map(), originals = new WeakMap(), held = new WeakMap();
    const focus = createPanelFocus(body, open);
    watch(open, value => {
      // Capture before Vue applies the closed class. A full panel must not
      // jump to a viewport-sized box before its first animated frame.
      if (body.value && !media.matches && !document.hidden && body.value.animate) {
        const targets = motionTargets(body.value);
        held.set(body.value, {height: visibleHeight(body.value, active.get(body.value)), clips: targets.clips,
          positions: new Map(targets.following)});
      }
      if (value) booted.value = true;
    }, {flush: 'sync'});

    function restore(el) {
      const original = originals.get(el);
      if (original) { el.style.height = original.height; el.style.overflow = original.overflow; originals.delete(el); }
      held.delete(el); delete el.dataset.nexusMotion; delete el.dataset.nexusMotionMode;
    }
    function cancel(el) {
      const state = active.get(el);
      if (!state) return;
      active.delete(el); state.peers?.delete(state);
      state.animations.forEach(animation => animation.cancel());
      announceMotion(state.root, state.peers);
    }
    function animate(el, entering) {
      cancel(el);
      if (!originals.has(el)) originals.set(el, {height: el.style.height, overflow: el.style.overflow});
      if (media.matches || !el.animate || document.hidden) { restore(el); return; }
      const snapshot = held.get(el);
      const from = snapshot?.height ?? el.getBoundingClientRect().height;
      // Measure the actual destination once, including padding. Using a
      // viewport cap causes the following section to teleport at either end.
      el.style.height = originals.get(el).height || 'auto';
      const full = el.getBoundingClientRect().height, to = entering ? full : 0;
      held.delete(el);
      el.dataset.nexusMotion = entering ? 'enter' : 'leave';
      const duration = entering ? 260 : 220;
      const options = {duration, easing: ease, fill: 'both'};
      const root = el.closest('#nexus-live-root'), panel = el.parentElement;
      let peers = root && running.get(root);
      if (root && !peers) { peers = new Set(); running.set(root, peers); }
      // If a second panel changes, move an existing compositor transition
      // into real flow at its current visible size before either continues.
      // This prevents transforms from competing or a short dialog snapping.
      for (const peer of peers || []) peer.toHeight?.();
      let viewport;
      for (let parent = el.parentElement; parent; parent = parent.parentElement) {
        if (/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) { viewport = parent; break; }
      }
      const following = [...(snapshot?.positions.keys() || [])].filter(node => node.isConnected);
      const clips = snapshot?.clips || [panel];
      // Large category groups can move on the compositor. Keep the flow at
      // its full size, reveal/clip the group, and translate following groups.
      // A short dialog or overlapping transition uses the continuous-height
      // path so host recentering and concurrent panel changes remain native.
      const availableScroll = viewport ? viewport.scrollHeight - full - viewport.clientHeight : 0;
      const composite = full > 300 && !peers?.size &&
        viewport && availableScroll >= viewport.scrollTop + 2 &&
        CSS.supports('clip-path', 'inset(0px)') && clips.every(node => getComputedStyle(node).clipPath === 'none') &&
        following.every(node => getComputedStyle(node).transform === 'none');
      const animations = [];
      if (composite) {
        el.style.height = `${full}px`;
        const clipRadii = clips.map(node => getComputedStyle(node).borderRadius);
        const starts = following.map(node => snapshot.positions.get(node) - node.getBoundingClientRect().top);
        clips.forEach((node, index) => {
          const radius = clipRadii[index];
          const clip = height => `inset(0px 0px ${Math.max(0, full - height)}px 0px round ${radius})`;
          animations.push(node.animate([{clipPath: clip(from)}, {clipPath: clip(to)}], options));
        });
        const offset = entering ? 0 : -full;
        following.forEach((node, index) => animations.push(node.animate([
          {transform: `translateY(${starts[index]}px)`}, {transform: `translateY(${offset}px)`},
        ], options)));
        // The reveal and its following sections must reach the same point on
        // the same frame, even when layer preparation spans two frames.
        // performance.now() shares the default document timeline's origin.
        // Its currentTime can still reflect the frame before a costly mount.
        const start = performance.now();
        for (const animation of animations) animation.startTime = start;
      } else {
        el.style.height = `${from}px`; el.style.overflow = 'hidden';
        animations.push(el.animate([{height: `${from}px`}, {height: `${to}px`}], options));
      }
      const state = {animations, peers, root, panel, from, full, mode: composite ? 'composite' : 'height', toHeight() {
        if (state.mode !== 'composite') return;
        const current = visibleHeight(el, state);
        const remaining = Math.max(80, duration - (state.animations[0].currentTime || 0));
        el.style.height = `${current}px`; el.style.overflow = 'hidden';
        state.animations.forEach(animation => animation.cancel());
        state.mode = 'height'; el.dataset.nexusMotionMode = 'height';
        const height = el.animate([{height: `${current}px`}, {height: `${to}px`}], {...options, duration: remaining});
        state.animations = [height]; height.finished.then(state.finish).catch(() => {});
      }, finish() {
        if (active.get(el) !== state) return;
        active.delete(el); peers?.delete(state);
        // Commit the final flow before removing the inverse transforms.
        restore(el); state.animations.forEach(animation => animation.cancel());
        announceMotion(root, peers);
      }};
      active.set(el, state); peers?.add(state); el.dataset.nexusMotionMode = state.mode;
      announceMotion(root, peers);
      animations[0].finished.then(state.finish).catch(() => {});
    }
    const reduce = () => { if (media.matches) for (const state of [...active.values()]) state.finish(); };
    watch(open, entering => { if (body.value) { focus.sync(); animate(body.value, entering); } }, {flush: 'post'});
    onMounted(() => { focus.sync(); media.addEventListener('change', reduce); });
    onBeforeUnmount(() => {
      media.removeEventListener('change', reduce);
      focus.stop();
      for (const el of active.keys()) { cancel(el); restore(el); }
    });
    // Retain the laid-out subtree after its first opening. display:none would
    // invalidate every nested size-query container on each re-expansion.
    // Hide closed controls from accessibility and keyboard navigation without
    // changing an inherited property on every retained descendant.
    return () => h('div', {...attrs, ref: body, 'aria-hidden': String(!open.value),
      onFocusinCapture: focus.guard, onClickCapture: focus.guard,
      class: ['v-expansion-panel-text nexus-panel-motion', {'nexus-panel-closed': !open.value}, attrs.class]},
    booted.value || props.eager || open.value ? [h('div', {class: 'v-expansion-panel-text__wrapper'}, slots.default?.())] : []);
  },
});
