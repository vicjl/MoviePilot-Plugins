"""Thread-to-async change notifications for authenticated SSE consumers."""
import asyncio
import json
from threading import Lock


class CacheEvents:
    """Coalesce cache writes without polling the filesystem or retaining data."""

    def __init__(self):
        self._lock = Lock()
        self._listeners = {}
        self._sequence = 0
        self._closed = False

    def _offer(self, queue, value):
        with self._lock:
            if self._closed and value is not None:
                return
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(value)

    def _broadcast(self, value, listeners):
        for key, (loop, queue) in listeners:
            try:
                loop.call_soon_threadsafe(self._offer, queue, value)
            except RuntimeError:
                with self._lock:
                    self._listeners.pop(key, None)

    def publish(self):
        with self._lock:
            if self._closed:
                return
            self._sequence += 1
            sequence = self._sequence
            listeners = list(self._listeners.items())
        self._broadcast(sequence, listeners)

    def close(self):
        with self._lock:
            self._closed = True
            listeners = list(self._listeners.items())
            self._listeners.clear()
        self._broadcast(None, listeners)

    async def stream(self, heartbeat=15):
        """Emit an initial handshake, changes, and comments keeping proxies alive."""
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=1)
        key = object()
        with self._lock:
            if self._closed:
                return
            self._listeners[key] = (loop, queue)
            sequence = self._sequence
        try:
            yield "event: ready\ndata: " + json.dumps({"sequence": sequence}) + "\n\n"
            while True:
                try:
                    sequence = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if sequence is None:
                    return
                yield "event: change\ndata: " + json.dumps({"sequence": sequence}) + "\n\n"
        finally:
            with self._lock:
                self._listeners.pop(key, None)
