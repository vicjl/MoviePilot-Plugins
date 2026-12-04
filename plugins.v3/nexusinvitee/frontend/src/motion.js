/** Keep motion local to changed cards; never animate an initial page load. */
export function createCardMotion(root) {
  const animations = new Set();
  const media = window.matchMedia('(prefers-reduced-motion: reduce)');
  const cards = () => root.value?.querySelectorAll('[data-nexus-card]') || [];
  const visible = rect => rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight;
  const canPlay = () => !media.matches && !document.hidden;
  function cancel() { for (const animation of animations) animation.cancel(); animations.clear(); }
  function preferenceChanged() { if (!canPlay()) cancel(); }
  media.addEventListener('change', preferenceChanged);
  function play(el, frames, options = {}) {
    if (!el.animate) return;
    const animation = el.animate(frames, {duration: 240, easing: 'cubic-bezier(.22,1,.36,1)', ...options});
    animations.add(animation);
    animation.finished.catch(() => {}).finally(() => animations.delete(animation));
  }
  return {
    capture() {
      if (!canPlay()) return null;
      const before = new Map();
      for (const el of cards()) {
        if (el.closest('.nexus-panel-closed')) continue;
        const rect = el.getBoundingClientRect();
        before.set(el.dataset.nexusCard, {rect, group: el.closest('[data-nexus-section]')?.dataset.nexusSection,
          text: visible(rect) ? el.textContent : null});
      }
      return before;
    },
    update(before) {
      if (!before?.size || !canPlay()) return;
      for (const el of cards()) {
        const old = before.get(el.dataset.nexusCard);
        if (!old || el.closest('.nexus-panel-closed')) continue;
        const now = el.getBoundingClientRect();
        if (!visible(now)) continue;
        const group = el.closest('[data-nexus-section]')?.dataset.nexusSection;
        if (old.group !== group) {
          // Cross-section reparenting can span screens. Keep feedback at the destination.
          play(el, [{opacity: .65, transform: `translateY(${group === '其他站点' ? -12 : 12}px)`}, {opacity: 1, transform: 'none'}]);
        } else {
          const x = old.rect.left - now.left, y = old.rect.top - now.top;
          if ((Math.abs(x) > 1 || Math.abs(y) > 1) && Math.abs(y) < window.innerHeight) {
            play(el, [{transform: `translate(${x}px,${y}px)`}, {transform: 'none'}]);
          } else if (old.text !== null && old.text !== el.textContent) {
            play(el, [{backgroundColor: 'rgba(var(--v-theme-primary),.08)'}, {backgroundColor: 'rgb(var(--v-theme-surface))'}]);
          }
        }
      }
    },
    stop() { media.removeEventListener('change', preferenceChanged); cancel(); },
  };
}
