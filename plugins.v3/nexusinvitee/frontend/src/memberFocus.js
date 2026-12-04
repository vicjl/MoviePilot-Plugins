import {defineComponent, h, inject, reactive} from 'vue';
import {payload, pluginPath} from './api.js';

export const memberFocusKey = Symbol('NexusMemberFocus');

export function createMemberFocus({props, client, mutation, notify}) {
  const usernames = reactive(new Set());
  const requests = reactive(new Map());
  let stopped = false, sequence = 0;

  return {
    usernames, requests,
    get sequence() { return sequence; },
    sync(names, started) {
      if (stopped || sequence !== started || !Array.isArray(names)) return;
      const next = new Set(names);
      for (const name of usernames) if (!next.has(name)) usernames.delete(name);
      for (const name of next) usernames.add(name);
    },
    async toggle(username) {
      if (stopped || !username || requests.has(username)) return;
      const request = new AbortController();
      requests.set(username, request);
      mutation(true);
      try {
        const result = payload(await client().post(pluginPath(props, 'toggle_focus'), {username},
          {feedback: 'silent', signal: request.signal}));
        if (stopped) return;
        if (typeof result?.is_focused !== 'boolean') throw new Error('未能确认关注状态，请重试');
        sequence++;
        if (result.is_focused) usernames.add(username);
        else usernames.delete(username);
        notify(result.is_focused ? `已关注 ${username}` : `已取消关注 ${username}`);
      } catch (failure) {
        if (!stopped) notify(failure.message || '关注操作失败，请重试', 'error');
      } finally {
        requests.delete(username);
        if (!stopped) mutation(false);
      }
    },
    stop() {
      stopped = true;
      for (const request of requests.values()) request.abort();
      requests.clear();
    },
  };
}

export const MemberFocusButton = defineComponent({
  name: 'NexusMemberFocusButton',
  props: {username: String, initiallyFocused: Boolean},
  setup(props) {
    const focus = inject(memberFocusKey, null);
    return () => {
      const username = props.username?.trim();
      if (!username) return null;
      const marked = focus?.usernames.has(username) ?? props.initiallyFocused;
      const busy = focus?.requests.has(username);
      const label = `关注 ${username}`;
      return h('button', {
        type: 'button', class: 'nexus-member-focus', title: marked ? `取消${label}` : label,
        'aria-label': label, 'aria-pressed': String(marked),
        'aria-busy': busy ? 'true' : undefined, 'aria-disabled': busy ? 'true' : undefined,
        disabled: !focus, onClick: () => focus?.toggle(username),
      }, [
        h('svg', {viewBox: '0 0 24 24', width: 20, height: 20, 'aria-hidden': 'true'}, [
          h('path', {d: 'M12 2.8l2.9 5.9 6.5.9-4.7 4.6 1.1 6.5-5.8-3.1-5.8 3.1 1.1-6.5-4.7-4.6 6.5-.9Z',
            fill: marked ? 'currentColor' : 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linejoin': 'round'}),
        ]),
      ]);
    };
  },
});
