"""Thread-safe tracing state, temporary frames and latest-wins workers."""
import atexit
import os
import pathlib
import shutil
import tempfile
import threading
import time
import traceback
from collections import OrderedDict

import cv2
import numpy as np

from phosphor.engine.trace_track import FlowCache, TrackCancelled, neighbourhood, segments, track_segment

LOW_CONFIDENCE = .5
_leftovers = set()


def _delete(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        _leftovers.add(path)
        return
    _leftovers.discard(path)


atexit.register(lambda: [_delete(p) for p in tuple(_leftovers)])


def clean_stale(folder=None, age=86400):
    """Remove abandoned frame caches after a crash."""
    for path in pathlib.Path(folder or tempfile.gettempdir()).glob('phosphor-trace-*.frames'):
        try:
            if time.time() - path.stat().st_mtime > age:
                _delete(str(path))
        except OSError:
            pass


class FrameCache:
    def __init__(self, count, width, height, folder=None):
        self._lock = threading.RLock()
        self.nbytes = count * width * height * 3
        needed = self.nbytes + 256 * 2**20
        if shutil.disk_usage(folder or tempfile.gettempdir()).free < needed:
            raise ValueError(f'Not enough free disk space for the frame cache: {needed / 2**30:.1f} GB needed. '
                             'Pick a smaller working size or a shorter range.')
        fd, self.path = tempfile.mkstemp(prefix='phosphor-trace-', suffix='.frames', dir=folder)
        os.close(fd)
        try:
            self.data = np.memmap(self.path, mode='w+', dtype=np.uint8, shape=(count, height, width, 3))
        except Exception:
            _delete(self.path)
            raise
        self.ready = np.zeros(count, bool)
        self._gray = OrderedDict()

    def mark_ready(self, i):
        with self._lock:
            self.ready[i] = True
            self._gray.pop(i, None)

    def ready_count(self):
        with self._lock:
            return int(self.ready.sum())

    def ready_copy(self):
        with self._lock:
            return self.ready.copy()

    def frame(self, i):
        with self._lock:
            return self.data[i].copy() if self.data is not None and self.ready[i] else None

    def gray(self, i):
        with self._lock:
            if self.data is None or not self.ready[i]:
                return None
            if i not in self._gray:
                self._gray[i] = cv2.cvtColor(self.data[i], cv2.COLOR_RGB2GRAY)
                if len(self._gray) > 8:
                    self._gray.popitem(last=False)
            self._gray.move_to_end(i)
            return self._gray[i].copy()

    def close(self):
        with self._lock:
            if self.data is not None:
                self.data.flush()
                mm = getattr(self.data, '_mmap', None)
                self.data = None
                if mm is not None:
                    try:
                        mm.close()
                    except BufferError:
                        pass  # Exported views own the mapping until released; deletion retries at exit.
                self._gray.clear()
                self.ready[:] = False
            _delete(self.path)

    clean_stale = staticmethod(clean_stale)


class TraceSession:
    def __init__(self, start, fps, count, width, height):
        clean_stale()
        self._lock = threading.RLock()
        self.start, self.fps, self.count = start, fps, count
        self.width, self.height = width, height
        self.times = start + np.arange(count) / fps
        self.keys = {}
        self.masks = {}
        self.confidence = np.full(count, np.nan, np.float32)
        self.version = 0
        self.flows = FlowCache()
        self._generations = {}
        self._serial = 0
        self._key_view = None  # key_frames() until the keys change (it is read for every frame).

    @property
    def key_serial(self):
        """Revision of the keys and explicit tracking invalidations."""
        with self._lock:
            return self._serial

    def _index(self, t):
        return round((t - self.start) * self.fps)

    def key_frames(self):
        with self._lock:
            if self._key_view is None:
                self._key_view = self._key_frames()
            return dict(self._key_view)

    def _key_frames(self):
        with self._lock:
            chosen = {}
            for t, mask in sorted(self.keys.items()):
                i = self._index(t)
                if 0 <= i < self.count and (i not in chosen or abs(t-self.times[i]) < chosen[i][0]):
                    chosen[i] = (abs(t-self.times[i]), mask)
            view = {i: cv2.resize(m.astype(np.uint8), (self.width, self.height),
                                  interpolation=cv2.INTER_NEAREST).astype(bool)
                    for i, (_, m) in chosen.items()}
            for mask in view.values(): mask.setflags(write=False)  # Shared by every caller.
            return view

    def _invalidate(self, index, old):
        current = self.key_frames()
        affected = set(neighbourhood(old, index, self.count) + neighbourhood(current, index, self.count))
        self._serial += 1
        for segment in affected:
            self._generations[segment] = self._serial
            a, b = segment
            for i in range(0 if a is None else a+1, self.count if b is None else b):
                self.masks.pop(i, None)
                self.confidence[i] = np.nan
        self.masks.pop(index, None)
        self.confidence[index] = np.nan
        self.version += 1
        return [s for s in segments(current, self.count) if s in affected]

    def clear_tracked(self):
        """Keep keys, invalidate every outstanding tracking result."""
        with self._lock:
            self.masks.clear()
            self.confidence[:] = np.nan
            self._serial += 1
            for segment in set(self._generations) | set(segments(self.key_frames(), self.count)):
                self._generations[segment] = self._serial
            self.version += 1

    def set_key(self, i, mask):
        with self._lock:
            if not 0 <= i < self.count:
                raise ValueError('Key frame index is out of range.')
            old = self.key_frames()
            self.keys = {t: m for t, m in self.keys.items() if self._index(t) != i}
            self.keys[float(self.times[i])] = np.asarray(mask, bool).copy()
            self._key_view = None
            return self._invalidate(i, old)

    def remove_key(self, i):
        with self._lock:
            if not 0 <= i < self.count:
                raise ValueError('Key frame index is out of range.')
            old = self.key_frames()
            if i not in old:
                return []
            self.keys = {t: m for t, m in self.keys.items() if self._index(t) != i}
            self._key_view = None
            return self._invalidate(i, old)

    def mask_at(self, i):
        with self._lock:
            key = self.key_frames().get(i)
            if key is not None:
                return key
            data = self.masks.get(i)
            return (None if data is None else np.unpackbits(np.frombuffer(data, np.uint8),
                    count=self.width*self.height).reshape(self.height, self.width).astype(bool))

    def state(self, i):
        with self._lock:
            if i in self.key_frames():
                return 'key'
            if i not in self.masks:
                return 'none'
            return 'low' if self.confidence[i] < LOW_CONFIDENCE else 'tracked'

    def pending_segments(self, order_near=None):
        with self._lock:
            result = [s for s in segments(self.key_frames(), self.count)
                      if any(i not in self.masks for i in self._interior(s))]
            if order_near is not None:
                result.sort(key=lambda s: min(abs(i-order_near) for i in self._interior(s)))
            return result

    def _interior(self, segment):
        a, b = segment
        return range(0 if a is None else a+1, self.count if b is None else b)

    def store(self, i, mask, confidence, generation):
        with self._lock:
            for s in segments(self.key_frames(), self.count):
                if i in self._interior(s) and generation == self._generations.get(s, 0):
                    self.masks[i] = np.packbits(mask.ravel()).tobytes()
                    self.confidence[i] = confidence
                    self.version += 1
                    return

    def track(self, cache, cancel=None, order_near=None, pace=None, tracker=None):
        def gray(i):
            while True:
                if cancel is not None and cancel():
                    raise TrackCancelled()
                image = cache.gray(i)
                if image is not None:
                    return image
                time.sleep(.02)
        def rgb_at(i):
            while True:
                if cancel is not None and cancel():
                    raise TrackCancelled()
                image = cache.frame(i)
                if image is not None:
                    return image
                time.sleep(.02)
        for segment in self.pending_segments(order_near):
            with self._lock:
                keys = self.key_frames()
                if segment not in segments(keys, self.count):
                    continue
                generation = self._generations.get(segment, 0)
                a, b = segment
            emit = lambda i, m, c: self.store(i, m, c, generation)
            if tracker is None:
                track_segment(gray, self.count, a, keys.get(a), b, keys.get(b), self.flows,
                              cancel=cancel, pace=pace, emit=emit)
            else:
                tracker.track_segment(rgb_at, self.count, a, keys.get(a), b, keys.get(b),
                                      cancel=cancel, pace=pace, emit=emit)

    def all_masks(self):
        with self._lock:
            if not self.key_frames():
                raise ValueError('Paint a mask on at least one frame first.')
            result = [self.mask_at(i) for i in range(self.count)]
            if any(m is None for m in result):
                raise ValueError('Some frames are not tracked yet.')
            return result

    def saved_keys(self):
        with self._lock:
            return tuple((t, m.copy()) for t, m in sorted(self.keys.items())
                         if 0 <= self._index(t) < self.count)

    def tracked_count(self):
        with self._lock:
            return len(self.masks) + len(self.key_frames())

    def outside_count(self):
        with self._lock:
            return len(self.keys) - len(self.saved_keys())

    def load_keys(self, items):
        with self._lock:
            self.keys.update((float(t), np.asarray(m, bool).copy()) for t, m in items)
            self._key_view = None
            self.masks.clear()
            self.confidence[:] = np.nan
            self._serial += 1
            self._generations = {s: self._serial for s in segments(self.key_frames(), self.count)}
            self.version += 1

    def rebased(self, start, fps, count, width, height):
        with self._lock:
            result = TraceSession(start, fps, count, width, height)
            result.load_keys(self.keys.items())
            return result


class Workers:
    def __init__(self):
        self._condition = threading.Condition(threading.RLock())
        self._threads, self._pending, self._running, self._latest = {}, {}, {}, {}
        self._results = []
        self._token = 0
        self._closed = False

    def submit(self, channel, fn, *args, queue=False):
        with self._condition:
            if self._closed:
                raise RuntimeError('Trace workers are closed.')
            if not queue and channel in self._running:
                self._running[channel].set()
            self._token += 1
            self._latest[channel] = self._token
            if not queue: self._pending[channel] = []
            self._pending.setdefault(channel, []).append((self._token, fn, args))
            if channel not in self._threads:
                thread = threading.Thread(target=self._run, args=(channel,), daemon=True,
                                          name='trace-' + channel)
                self._threads[channel] = thread
                thread.start()
            self._condition.notify_all()
            return self._token

    def latest(self, channel):
        with self._condition:
            return self._latest.get(channel)

    def busy(self, channel):
        with self._condition:
            return (channel in self._pending or channel in self._running
                    or any(r[0] == channel for r in self._results))

    def take(self):
        with self._condition:
            result, self._results = self._results, []
            return result

    def _run(self, channel):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or channel in self._pending)
                if self._closed:
                    return
                token, fn, args = self._pending[channel].pop(0)
                if not self._pending[channel]: del self._pending[channel]
                stop = threading.Event()
                self._running[channel] = stop
            result = error = None
            try:
                result = fn(*args, cancel=stop.is_set)
            except Exception as exc:
                error = exc
                traceback.clear_frames(error.__traceback__)
            with self._condition:
                if not self._closed:
                    self._results.append((channel, token, result, error))
                self._running.pop(channel, None)
            del result, error, fn, args

    def exited(self):
        return all(not thread.is_alive() for thread in self._threads.values())

    def close(self, timeout=5):
        with self._condition:
            self._closed = True
            self._pending.clear()
            for stop in self._running.values():
                stop.set()
            self._condition.notify_all()
            threads = list(self._threads.values())
        deadline = time.monotonic() + timeout
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(max(0, deadline-time.monotonic()))
        with self._condition:
            self._results.clear()
        return all(not thread.is_alive() for thread in threads)
