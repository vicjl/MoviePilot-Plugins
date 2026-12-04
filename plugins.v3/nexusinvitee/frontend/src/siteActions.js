import {nextTick, reactive} from 'vue';
import {pluginPath} from './api.js';

export const siteActionsKey = Symbol('NexusSiteActions');

/** Native Vue state owns feedback instead of properties on DOM buttons. */
export function createSiteActions({props, root, client, mutation, synchronize, notify}) {
  const busy = reactive(new Map());
  const panels = reactive(new Map());
  const requests = new Set();
  let stopped = false;
  const routes = {refresh: 'refresh_site', pin: 'toggle_pin', bottom: 'toggle_pin_bottom'};
  return {
    busy, panels,
    async perform(action, site, id) {
      if (stopped || busy.has(site) || !routes[action]) return;
      const active = document.activeElement;
      const restoreFocus = active?.dataset.nexusSite === site && active.matches(':focus-visible');
      busy.set(site, action);
      const controller = new AbortController();
      requests.add(controller);
      let released = false;
      const release = () => { if (!released) { released = true; mutation(false); } };
      mutation(true);
      try {
        const raw = await client().post(pluginPath(props, routes[action]),
          action === 'refresh' ? {site_id: id} : {site_name: site},
          {feedback: 'silent', signal: controller.signal});
        const response = raw && typeof raw.status === 'number' ? raw.data : raw;
        if (!response?.success) throw new Error(response?.message || '操作未成功，请重试');
        if (!stopped) {
          release();
          await synchronize({site, action});
          if (!stopped) notify(response.message || '操作完成');
        }
      } catch (failure) {
        if (!stopped) notify(failure.message || '请求失败，请重试', 'error');
      } finally {
        busy.delete(site); release(); requests.delete(controller);
        await nextTick();
        if (!stopped && restoreFocus && (document.activeElement === document.body || document.activeElement === active)) {
          [...(root.value?.querySelectorAll('[data-nexus-action]') || [])]
            .find(el => el.dataset.nexusSite === site && el.dataset.nexusAction === action)?.focus({preventScroll: true});
        }
      }
    },
    stop() {
      stopped = true;
      for (const request of requests) request.abort();
      requests.clear(); busy.clear(); panels.clear();
    },
  };
}
