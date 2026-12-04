import catalog from '../../assets/stat-icons.json';

let sequence = 0;
export const iconMotionKey = Symbol('NexusIconMotion');

/** Start visible icons in small frame batches; pause while the page is busy or hidden. */
export function createIconMotion(root) {
  const media = window.matchMedia('(prefers-reduced-motion: reduce)');
  const entries = new Map();
  let element, observer, cancelPending, resumeTimer;
  let supported = false, activated = false, busy = false, stopped = false;
  const canPlay = () => activated && !stopped && !busy && !document.hidden && !media.matches;

  function sync(entry) {
    if (!entry.svg) return;
    const playing = canPlay() && entry.visible;
    if (entry.playing !== playing) {
      if (playing) entry.svg.unpauseAnimations();
      else entry.svg.pauseAnimations();
      entry.svg.dataset.nexusIconMotion = playing ? 'playing' : 'paused';
      entry.playing = playing;
    }
  }

  function addDrawing(entry) {
    entry.prepared = true;
    entry.slot.innerHTML = entry.artwork.animated.replaceAll('__NEXUS_ICON__', `nexus-motion-${++sequence}-`);
    const svg = entry.slot.firstElementChild;
    svg.pauseAnimations();
    svg.setCurrentTime(0);
    entry.svg = svg;
    entry.symbol.setAttribute('data-nexus-icon-active', '');
    sync(entry);
  }

  function nextEntry() {
    for (const entry of entries.values()) {
      if (entry.visible && !entry.prepared) return entry;
    }
  }

  function prepareNext() {
    cancelPending = undefined;
    if (!canPlay()) return;
    const started = performance.now();
    for (let prepared = 0; prepared < 3; prepared++) {
      const entry = nextEntry();
      if (!entry) break;
      addDrawing(entry);
      if (performance.now() - started >= 4) break;
    }
    schedule();
  }

  function schedule() {
    if (cancelPending || !canPlay() || !nextEntry()) return;
    const frame = window.requestAnimationFrame(prepareNext);
    cancelPending = () => window.cancelAnimationFrame(frame);
  }

  function syncAll() {
    if (!canPlay()) {
      cancelPending?.();
      cancelPending = undefined;
    }
    for (const entry of entries.values()) sync(entry);
    schedule();
  }

  function panelMotion({detail}) {
    window.clearTimeout(resumeTimer);
    if (!detail.active) {
      resumeTimer = window.setTimeout(() => { busy = false; syncAll(); }, 60);
      return;
    }
    if (!busy) {
      busy = true;
      syncAll();
    }
  }

  function remove(entry) {
    observer?.unobserve(entry.symbol);
    entry.svg?.pauseAnimations();
    entry.slot.replaceChildren();
    entry.symbol.removeAttribute('data-nexus-icon-active');
    entries.delete(entry.symbol);
  }

  return {
    start() {
      const svg = window.SVGSVGElement?.prototype;
      if (typeof svg?.setCurrentTime !== 'function' || typeof svg.pauseAnimations !== 'function'
          || typeof svg.unpauseAnimations !== 'function') return;
      supported = true;
      element = root.value;
      if (window.IntersectionObserver) {
        observer = new IntersectionObserver(changes => {
          for (const {target, isIntersecting} of changes) {
            const entry = entries.get(target);
            if (entry && entry.visible !== isIntersecting) {
              entry.visible = isIntersecting;
              sync(entry);
            }
          }
          schedule();
        });
      }
      document.addEventListener('visibilitychange', syncAll);
      media.addEventListener('change', syncAll);
      element?.addEventListener('nexus:panel-motion', panelMotion);
    },
    observe(symbol) {
      if (!supported || stopped) return;
      const kind = symbol.dataset.nexusIconRole, previous = entries.get(symbol);
      if (previous?.kind === kind) return;
      if (previous) remove(previous);
      const slot = symbol.querySelector('.nexus-symbol-motion');
      if (!slot || !Object.hasOwn(catalog.icons, kind)) return;
      entries.set(symbol, {symbol, kind, slot, artwork: catalog.icons[kind], visible: !observer});
      if (observer) observer.observe(symbol);
      else schedule();
    },
    unobserve(symbol) {
      const entry = entries.get(symbol);
      if (entry) remove(entry);
    },
    activate() { activated = supported; schedule(); },
    stop() {
      stopped = true;
      cancelPending?.();
      window.clearTimeout(resumeTimer);
      observer?.disconnect();
      document.removeEventListener('visibilitychange', syncAll);
      media.removeEventListener('change', syncAll);
      element?.removeEventListener('nexus:panel-motion', panelMotion);
      for (const entry of entries.values()) remove(entry);
    },
  };
}
