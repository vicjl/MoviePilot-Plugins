export function payload(raw) {
  if (raw && typeof raw.status === 'number' && raw.data !== undefined) raw = raw.data;
  if (raw && typeof raw.success === 'boolean') {
    if (!raw.success) throw new Error(raw.message || '请求未成功');
    return raw.data;
  }
  return raw;
}

export function clientFor(props) {
  const api = props.api || window.MoviePilotAPI;
  if (!api) throw new Error('宿主未提供 MoviePilotAPI，请更新前端');
  return api;
}

export function pluginPath(props, path) {
  return 'plugin/' + (props.sourcePluginId || props.pluginId || 'nexusinvitee') + '/' + path;
}

export const hostProps = {
  api: {type: [Object, Function], default: null},
  pluginId: {type: String, default: 'nexusinvitee'},
  sourcePluginId: {type: String, default: ''},
};

/** One authenticated streaming request. Timers are reconnects, never polling. */
export function subscribe(api, url, onChange, onStatus = () => {}) {
  let stopped = false, abort, reconnect, attempt = 0;
  async function connect() {
    clearTimeout(reconnect);
    if (stopped || document.hidden || abort) return;
    const controller = new AbortController();
    abort = controller;
    try {
      onStatus('connecting');
      const raw = await api.get(url, {adapter: 'fetch', responseType: 'stream', timeout: 0,
        signal: controller.signal, feedback: 'silent', skipConnectionTracking: true,
        headers: {Accept: 'text/event-stream'}});
      const stream = raw?.getReader ? raw : raw?.data;
      if (!stream?.getReader) throw new Error('当前前端不支持流式响应，请更新前端');
      const reader = stream.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      try {
        while (!stopped && !controller.signal.aborted) {
          const {value, done} = await reader.read();
          if (done) throw new Error('实时连接已断开');
          buffer += decoder.decode(value, {stream: true});
          if (buffer.length > 1048576) throw new Error('实时事件过大');
          let match;
          while ((match = /\r?\n\r?\n/.exec(buffer))) {
            const frame = buffer.slice(0, match.index);
            buffer = buffer.slice(match.index + match[0].length);
            const lines = frame.split(/\r?\n/);
            const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim();
            if (event === 'ready' || event === 'change') {
              attempt = 0;
              onStatus('connected');
              onChange();
            }
          }
        }
      } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
    } catch (error) {
      if (!stopped && !controller.signal.aborted && !document.hidden) {
        onStatus('disconnected');
        const status = error?.response?.status;
        if (status !== 401 && status !== 403) {
          reconnect = setTimeout(connect, Math.min(30000, 1000 * 2 ** Math.min(attempt++, 5)));
        }
      }
    } finally {
      if (abort === controller) abort = null;
      if (!stopped && !document.hidden && controller.signal.aborted) {
        clearTimeout(reconnect); reconnect = setTimeout(connect, 0);
      }
    }
  }
  function visibility() {
    if (document.hidden) { clearTimeout(reconnect); abort?.abort(); }
    else { connect(); }
  }
  document.addEventListener('visibilitychange', visibility);
  connect();
  return () => { stopped = true; clearTimeout(reconnect); abort?.abort(); document.removeEventListener('visibilitychange', visibility); };
}
