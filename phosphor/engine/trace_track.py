"""Optical-flow mask propagation without Qt."""
import os
import threading
from collections import OrderedDict, deque

import cv2
import numpy as np

cv2.setNumThreads(max(1, (os.cpu_count() or 2) // 2))
GRID = 360
_local = threading.local()
_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))


class TrackCancelled(Exception):
    """Tracking was superseded or stopped."""


def flow(source, target):
    """Dense source-to-target displacement in full-size pixels."""
    h, w = source.shape
    scale = min(1., GRID / max(h, w))
    small = (max(1, round(w * scale)), max(1, round(h * scale)))
    if not hasattr(_local, 'dis'):
        _local.dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    if scale < 1:
        source = cv2.resize(source, small, interpolation=cv2.INTER_AREA)
        target = cv2.resize(target, small, interpolation=cv2.INTER_AREA)
    result = _local.dis.calc(np.ascontiguousarray(source), np.ascontiguousarray(target), None)
    if scale < 1:
        result = cv2.resize(result, (w, h), interpolation=cv2.INTER_LINEAR)
        result *= np.array([w / small[0], h / small[1]], np.float32)
    return result.astype(np.float32)


class FlowCache:
    def __init__(self, max_bytes=512 * 2**20):
        self.max_bytes = max_bytes
        self._items = OrderedDict()
        self._lock = threading.RLock()

    @property
    def nbytes(self):
        with self._lock:
            return sum(v.nbytes for v in self._items.values())

    def clear(self):
        with self._lock:
            self._items.clear()

    def get_or_compute(self, i, j, gray_at):
        if abs(i - j) != 1:
            raise ValueError('Flow requires neighbouring frames.')
        with self._lock:
            key = (i, j)
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key].astype(np.float32)
        value = flow(gray_at(i), gray_at(j)).astype(np.float16)
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key].astype(np.float32)
            while self._items and self.nbytes + value.nbytes > self.max_bytes:
                self._items.popitem(last=False)
            if value.nbytes <= self.max_bytes:
                self._items[key] = value
            return value.astype(np.float32)


def _maps(displacement):
    y, x = np.indices(displacement.shape[:2], dtype=np.float32)
    return x + displacement[..., 0], y + displacement[..., 1]


def warp(mask, flow_to_source):
    x, y = _maps(flow_to_source)
    result = cv2.remap(mask.astype(np.float32), x, y, cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=0) >= .5
    result = cv2.morphologyEx(result.astype(np.uint8), cv2.MORPH_OPEN, _kernel)
    return cv2.morphologyEx(result, cv2.MORPH_CLOSE, _kernel).astype(bool)


def consistency(forward, backward, mask):
    image = mask.astype(np.uint8)
    band = cv2.dilate(image, _kernel, iterations=3) != cv2.erode(image, _kernel, iterations=3)
    if not band.any():
        return 1.
    x, y = _maps(forward)
    reverse = cv2.remap(backward, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    error = np.linalg.norm(forward + reverse, axis=2)
    return float(np.mean(error[band] < 1.5))


def is_cut(gray_a, gray_b):
    if np.abs(gray_a.astype(np.float32) - gray_b).mean() > 40:
        return True
    hist = [cv2.calcHist([g], [0], None, [64], [0, 256]) for g in (gray_a, gray_b)]
    return cv2.compareHist(*hist, cv2.HISTCMP_CORREL) < .5


def sdf(mask):
    if not mask.any():
        return np.full(mask.shape, 1e6, np.float32)
    if mask.all():
        return np.full(mask.shape, -1e6, np.float32)
    return (cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 3)
            - cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3))


def combine(front, cf, back, cb, t, a, b, empty):
    """Combine two propagated masks using confidence and distance to their keys."""
    if front is None:
        result = empty if back is None else back
    elif back is None:
        result = front
    else:
        df, db = (b-t)/(b-a), (t-a)/(b-a)
        wf, wb = df * cf, db * cb
        if wf + wb < 1e-6:
            wf, wb = df, db
        union = np.count_nonzero(front | back)
        iou = np.count_nonzero(front & back) / union if union else 1.
        result = ((wf * sdf(front) + wb * sdf(back)) / (wf+wb) < 0
                  if iou >= .5 else (front if wf >= wb else back))
    return result, max(cf, cb)


def segments(keys, count):
    keys = sorted(k for k in keys if 0 <= k < count)
    if not keys:
        return []
    result = [(a, b) for a, b in zip(keys, keys[1:]) if b - a > 1]
    if keys[0] > 0:
        result.insert(0, (None, keys[0]))
    if keys[-1] < count - 1:
        result.append((keys[-1], None))
    return result


def neighbourhood(keys, index, count):
    return [(a, b) for a, b in segments(keys, count)
            if (a is None or a <= index) and (b is None or index <= b)]


def track_segment(gray_at, count, a, mask_a, b, mask_b, flows,
                  cancel=None, emit=None, pace=None):
    """Stream final masks for one interval between painted frames."""
    def check():
        if cancel is not None and cancel():
            raise TrackCancelled()
    def finish(t, mask, score):
        if emit is not None:
            emit(t, mask, score)
        if pace is not None:
            pace()
        check()
    def walk(key, mask, stop, step):
        scores = deque(maxlen=3)
        confidence = 1.
        reached = True
        for t in range(key + step, stop, step):
            check()
            previous = t - step
            if reached and is_cut(gray_at(previous), gray_at(t)):
                reached = False
            if reached:
                fw = flows.get_or_compute(previous, t, gray_at)
                bw = flows.get_or_compute(t, previous, gray_at)
                scores.append(consistency(fw, bw, mask))
                confidence = min(confidence, float(np.mean(scores)))
                mask = warp(mask, bw)
                yield t, mask, confidence
            else:
                yield t, None, 0.
    check()
    if a is None and b is None:
        return
    shape = (mask_a if a is not None else mask_b).shape
    empty = np.zeros(shape, bool)
    if a is None or b is None:
        key, mask, stop, step = (b, mask_b, -1, -1) if a is None else (a, mask_a, count, 1)
        for t, m, c in walk(key, mask, stop, step):
            finish(t, empty if m is None else m, c)
        return
    forward = {}  # Bit-packed: a full-minute segment would hold 1,800 unpacked masks.
    size = shape[0]*shape[1]
    for t, m, c in walk(a, mask_a, b, 1):
        forward[t] = (None if m is None else np.packbits(m.ravel()), c)
        if pace is not None:
            pace()
        check()
    for t, back, cb in walk(b, mask_b, a, -1):
        front, cf = forward.pop(t)
        if front is not None:
            front = np.unpackbits(front, count=size).reshape(shape).astype(bool)
        result, confidence = combine(front, cf, back, cb, t, a, b, empty)
        finish(t, result, confidence)
