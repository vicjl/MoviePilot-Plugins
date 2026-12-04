/** One clock, separate surfaces: ancestor opacity would isolate backdrop blur. */
export function createDialogMotion(getRoot) {
  const media = window.matchMedia('(prefers-reduced-motion: reduce)');
  let state = null;
  function reset() {
    if (!state) return;
    const old = state; state = null;
    old.animations.forEach(animation => animation.cancel()); delete old.el.dataset.nexusDialogMotion;
  }
  function play(entering) {
    const el = getRoot();
    const content = el?.querySelector('.v-overlay__content'), scrim = el?.querySelector('.v-overlay__scrim');
    const continuing = !!el && state?.el === el;
    const from = content && (continuing || !entering) ? getComputedStyle(content).opacity : 0;
    const filter = scrim ? getComputedStyle(scrim).filter : 'none';
    const baseFilter = continuing ? state.baseFilter : filter === 'none' ? '' : filter;
    const scrimFrom = continuing ? Number(filter.match(/opacity\(([^)]+)\)\s*$/)?.[1] ?? from) : entering ? 0 : 1;
    reset();
    if (!content || media.matches || !content.animate || document.hidden) return Promise.resolve(true);
    el.dataset.nexusDialogMotion = entering ? 'enter' : 'leave';
    const options = {duration: entering ? 160 : 120, easing: 'cubic-bezier(.2,0,0,1)', fill: 'both'};
    const animations = [content.animate([{opacity: from}, {opacity: entering ? 1 : 0}], options)];
    // Native fade classes set opacity!important. Fade the scrim's own filter
    // instead, preserving its backdrop-filter and the host's other filters.
    if (scrim) animations.push(scrim.animate([
      {filter: `${baseFilter} opacity(${scrimFrom})`.trim()},
      {filter: `${baseFilter} opacity(${entering ? 1 : 0})`.trim()},
    ], options));
    const clock = document.timeline.currentTime;
    if (clock != null) animations.forEach(animation => { animation.startTime = clock; });
    const current = {el, animations, baseFilter}; state = current;
    return Promise.all(animations.map(animation => animation.finished)).then(() => {
      if (state !== current) return false;
      // Leave stays transparent until the controlled native dialog is closed.
      if (entering) reset();
      return true;
    }, () => false);
  }
  const reduce = () => { if (media.matches) state?.animations.forEach(animation => animation.finish()); };
  media.addEventListener('change', reduce);
  return {enter: () => play(true), leave: () => play(false), reset,
    stop() { media.removeEventListener('change', reduce); reset(); }};
}
