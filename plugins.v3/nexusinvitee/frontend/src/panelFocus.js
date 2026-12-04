// Native inert invalidates the style of every descendant in a retained panel.
// Only its interactive descendants need their keyboard navigation changed.
const selector = 'a[href],area[href],button,input,select,textarea,iframe,[tabindex],[contenteditable],summary,audio[controls],video[controls]';
const locked = new WeakMap();

export function createPanelFocus(body, open) {
  const owner = {}, controls = new Set();
  let observer;

  function release(el) {
    controls.delete(el);
    const state = locked.get(el);
    if (!state) return;
    state.owners.delete(owner);
    if (state.owners.size) return;
    // Preserve a new explicit value if a component updated it just before opening.
    if (el.getAttribute('tabindex') === '-1') {
      if (state.value === null) el.removeAttribute('tabindex');
      else el.setAttribute('tabindex', state.value);
    }
    locked.delete(el);
  }

  function stop() {
    observer?.disconnect();
    observer = undefined;
    for (const control of controls) release(control);
  }

  function title() {
    return [...(body.value?.parentElement?.children || [])].find(el => el.classList.contains('v-expansion-panel-title'));
  }

  function sync() {
    if (open.value) { stop(); return; }
    const el = body.value;
    if (!el) return;
    if (el.contains(document.activeElement)) title()?.focus({preventScroll: true});
    for (const control of controls) {
      if (!el.contains(control)) release(control);
    }
    for (const control of el.querySelectorAll(selector)) {
      let state = locked.get(control);
      if (!state) { state = {value: control.getAttribute('tabindex'), owners: new Set()}; locked.set(control, state); }
      state.owners.add(owner);
      controls.add(control);
      const value = control.getAttribute('tabindex');
      if (value !== '-1') {
        state.value = value;
        control.setAttribute('tabindex', '-1');
      }
    }
    if (!observer) {
      observer = new MutationObserver(sync);
      observer.observe(el, {
        childList: true, subtree: true, attributes: true,
        attributeFilter: ['tabindex', 'href', 'contenteditable', 'controls'],
      });
    }
  }

  function guard(event) {
    if (open.value) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.type === 'focusin') title()?.focus({preventScroll: true});
  }

  return {sync, guard, stop};
}
