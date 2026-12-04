(function (vnode) {
  const root = vnode.el;
  const providers = ['moviepilot', 'browserless'];
  const config = model;
  if (!Array.isArray(config.challenge_order)) {
    const order = String(config.challenge_order || providers.join(',')).toLowerCase().replace(/，/g, ',').split(',').map(v => v.trim() === 'mp' ? 'moviepilot' : v.trim());
    config.challenge_order = [...new Set([...order, ...providers])].filter(v => providers.includes(v) && config['challenge_' + v + '_enabled']);
  }
  if (root.__nexusSort) { root.__nexusSort.update(); return; }
  let pointer = null, suppressClick = false;
  const listeners = [];
  const live = document.createElement('span');
  live.setAttribute('aria-live', 'polite');
  live.style.cssText = 'position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)';
  root.appendChild(live);
  const chipAt = target => target && target.closest && target.closest('[data-nexus-provider]');
  const listen = (el, event, fn, options) => { el.addEventListener(event, fn, options); listeners.push(() => el.removeEventListener(event, fn, options)); };
  function update() {
    const selected = config.challenge_order || [];
    root.querySelectorAll('.v-select__selection .v-chip').forEach((chip, index) => {
      const value = selected[index];
      if (!value) return;
      chip.dataset.nexusProvider = value;
      chip.draggable = false;
      chip.tabIndex = 0;
      chip.style.touchAction = 'none';
      chip.style.cursor = 'grab';
      chip.title = '拖动调整顺序；Alt + 方向键移动';
      chip.setAttribute('aria-label', (index + 1) + '. ' + chip.textContent.trim() + '，可拖动排序，Alt 加方向键移动');
    });
  }
  function move(value, target) {
    const order = [...config.challenge_order];
    const from = order.indexOf(value), to = order.indexOf(target);
    if (from < 0 || to < 0 || from === to) return;
    order.splice(to, 0, order.splice(from, 1)[0]);
    config.challenge_order = order;
    live.textContent = '已移动到第 ' + (to + 1) + ' 位';
    requestAnimationFrame(() => { update(); root.querySelector('[data-nexus-provider="' + value + '"]')?.focus({preventScroll: true}); });
  }
  listen(root, 'keydown', event => {
    const chip = chipAt(event.target);
    if (!chip || !event.altKey || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault(); event.stopPropagation();
    const order = config.challenge_order;
    const index = order.indexOf(chip.dataset.nexusProvider);
    const next = index + (['ArrowLeft', 'ArrowUp'].includes(event.key) ? -1 : 1);
    if (next >= 0 && next < order.length) move(order[index], order[next]);
  });
  listen(root, 'pointerdown', event => {
    const chip = chipAt(event.target);
    if (!chip || event.button !== 0 || event.target.closest('.v-chip__close')) return;
    event.preventDefault(); event.stopPropagation();
    pointer = { id: event.pointerId, value: chip.dataset.nexusProvider, x: event.clientX, y: event.clientY, moved: false, target: null };
  }, true);
  function clearDrag() { root.querySelectorAll('[data-nexus-provider]').forEach(chip => { chip.style.opacity = ''; chip.style.outline = ''; }); }
  listen(document, 'pointermove', event => {
    if (!pointer || pointer.id !== event.pointerId) return;
    if (Math.hypot(event.clientX - pointer.x, event.clientY - pointer.y) > 6) pointer.moved = true;
    if (!pointer.moved) return;
    event.preventDefault();
    clearDrag();
    const source = root.querySelector('[data-nexus-provider="' + pointer.value + '"]');
    if (source) source.style.opacity = '0.5';
    const chip = chipAt(document.elementFromPoint(event.clientX, event.clientY));
    pointer.target = chip && root.contains(chip) ? chip.dataset.nexusProvider : null;
    if (pointer.target) chip.style.outline = '2px solid currentColor';
  }, { passive: false });
  listen(document, 'pointerup', event => {
    if (!pointer || pointer.id !== event.pointerId) return;
    if (pointer.moved) { if (pointer.target) move(pointer.value, pointer.target); suppressClick = true; setTimeout(() => { suppressClick = false; }, 0); }
    clearDrag();
    pointer = null;
  });
  listen(document, 'pointercancel', () => { pointer = null; clearDrag(); });
  listen(root, 'click', event => { if (suppressClick) { event.preventDefault(); event.stopImmediatePropagation(); suppressClick = false; } }, true);
  root.__nexusSort = { update, destroy() { listeners.forEach(remove => remove()); live.remove(); delete root.__nexusSort; } };
  requestAnimationFrame(update);
})
