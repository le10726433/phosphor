"""Scene frequency and deterministic frame-integrated phase, without Qt.

Chunk arrays share a bounded LRU; evicted chunks rebuild from stored start sums.
Evicting a key also drops its start sums, so its next request starts at frame zero.
Expression evaluation is always outside the cache lock.
"""
from collections import OrderedDict, namedtuple
from threading import Lock
import math
import numpy as np

from phosphor.audio.score_source import TONE_RANGE
from phosphor.engine import automation, function_plot
from phosphor.engine.transforms import Param
from phosphor.engine.identity_cache import Identity

NOTES, FREQUENCY = 'notes', 'frequency'
DRIVES = (NOTES, FREQUENCY)
DEFAULT_FREQUENCY = 110.
CHUNK_FRAMES = 1024
FREQUENCY_CACHE_BYTES = 16 * 2**20
FREQUENCY_CACHE_KEYS = 64
_lock = Lock()
_keys, _chunks = OrderedDict(), OrderedDict()
_bytes = _builds = 0
CacheInfo = namedtuple('CacheInfo', 'keys chunks bytes builds')
# Highest anchor frame: 100,000 beats at 20 BPM is 300,000 s, 7.2e7 frames at 240 Hz. A bound keeps frame times
# exact in float64 and frame indices inside int64.
MAX_ANCHOR_FRAME = 10**9


def _number(value):
    """A finite int or float (an int too large for a float is finite, but not a usable number)."""
    if type(value) is int: return abs(value) < 2**53
    return type(value) is float and math.isfinite(value)


def validate_frequency(param):
    if (not isinstance(param, Param) or not _number(param.value)
            or not TONE_RANGE[0] <= param.value <= TONE_RANGE[1]):
        raise ValueError(f'Frequency must be {TONE_RANGE[0]:g}–{TONE_RANGE[1]:g} Hz.')
    if not isinstance(param.expression, str): raise ValueError('Frequency: expression must be text.')
    if param.expression: function_plot.beam_function(param.expression, (), 'Frequency')
    automation.validate_points(param.points, 'Frequency')


def validate_anchor(anchor):
    if anchor is None: return
    if not isinstance(anchor, tuple) or len(anchor) != 3:
        raise ValueError('Frequency anchor: expected a (frame, phase, frequency) tuple.')
    frame, phase, frequency = anchor
    if type(frame) is not int or not 0 <= frame <= MAX_ANCHOR_FRAME:
        raise ValueError(f'Frequency anchor: frame must be an integer from 0 to {MAX_ANCHOR_FRAME:,}.')
    if not _number(phase) or not 0 <= phase < 1:
        raise ValueError('Frequency anchor: phase must be finite and in [0, 1).')
    if not _number(frequency) or not TONE_RANGE[0] <= frequency <= TONE_RANGE[1]:
        raise ValueError('Frequency anchor: frequency must be finite and inside TONE_RANGE.')


def anchor_phase(phase):
    phase = phase % 1.0
    return 0.0 if phase == 1.0 else phase


def _raw(param, tempo, times):
    beats = tempo.beats(times) if hasattr(tempo, 'beats') else times * tempo / 60.
    return (function_plot.evaluate_beam(function_plot.beam_function(param.expression, ()), t=times, p=beats)
            if param.expression else float(param.value))


def frame_frequencies(param, tempo, drawing_hz, k0, count):
    times = np.arange(k0, k0 + count, dtype=np.float64) / drawing_hz
    gain = automation.gain_at(param.points, param.clock, times) if param.points else 1.
    with np.errstate(all='ignore'):
        value = _raw(param, tempo, times) * gain
        value = np.where(np.isfinite(value), value, param.value * gain)
    return np.array(np.broadcast_to(np.clip(value, *TONE_RANGE), times.shape), dtype=np.float64)


def top_frequency(param, tempo, start, end):
    if not param.expression: return param.value
    raw = np.broadcast_to(_raw(param, tempo, np.linspace(start, end, 64)), (64,))
    finite = raw[np.isfinite(raw)]
    return float(np.clip(np.max(finite), *TONE_RANGE)) if len(finite) else param.value


def _constant(param):
    return not param.expression and (not param.points or not param.clock)


def _chunk(key, number):
    global _bytes, _builds
    while True:
        with _lock:
            if key not in _keys:
                _keys[key] = (key[3][1] if len(key) == 4 else 0.,)
                while len(_keys) > FREQUENCY_CACHE_KEYS:
                    old, _ = _keys.popitem(last=False)
                    for ck in tuple(_chunks):
                        if ck[0] == old:
                            f, s = _chunks.pop(ck); _bytes -= f.nbytes + s.nbytes
            _keys.move_to_end(key)
            if (key, number) in _chunks:
                _chunks.move_to_end((key, number))
                return _chunks[key, number]
            starts = _keys[key]
            c = min(number, len(starts) - 1)
            start = starts[c]
        param, tempo, hz = key[:3]
        anchor = key[3] if len(key) == 4 else None
        tempo = tempo.value if isinstance(tempo, Identity) else tempo
        if anchor:
            f = frame_frequencies(param.value, tempo, hz, anchor[0] + c * CHUNK_FRAMES, CHUNK_FRAMES + 1)
            if c == 0: f[0] = anchor[2]
        else:
            f = frame_frequencies(param.value, tempo, hz, c * CHUNK_FRAMES, CHUNK_FRAMES + 1)
        s = start + np.concatenate(([0.], np.cumsum((f[:-1] + f[1:]) * (0.5 / hz))))
        f.setflags(write=False); s.setflags(write=False)
        with _lock:
            _builds += 1
            current = _keys.get(key, ())
            if len(current) <= c: continue
            if (key, c) not in _chunks:
                _chunks[key, c] = f, s
                _bytes += f.nbytes + s.nbytes
            else: f, s = _chunks[key, c]
            if c == len(current) - 1: _keys[key] = current + (float(s[-1]),)
            while _bytes > FREQUENCY_CACHE_BYTES and _chunks:
                _, (ef, es) = _chunks.popitem(last=False); _bytes -= ef.nbytes + es.nbytes
            if c == number: return f, s


def cache_info():
    with _lock: return CacheInfo(len(_keys), len(_chunks), _bytes, _builds)


def cache_clear():
    global _bytes, _builds
    with _lock:
        _keys.clear(); _chunks.clear(); _bytes = _builds = 0


class FrequencySource:
    """One full-scale sine, integrated from scene zero or a saved frame anchor."""
    def __init__(self, settings):
        self.param, self.tempo, self.hz = settings.frequency, settings.tempo, settings.drawing_hz
        self.constant = _constant(self.param)
        self.anchor = settings.frequency_anchor
        self.start_frame = self.anchor[0] if self.anchor and not self.constant else 0
        self.key = (Identity(self.param), Identity(self.tempo) if hasattr(self.tempo, 'beats') else self.tempo, self.hz)
        if self.anchor and not self.constant: self.key += (self.anchor,)
        self.value = (float(np.clip(self.param.value * self.param.points[0][1], *TONE_RANGE))
                      if self.constant and self.param.points else self.param.value)

    def _values(self, times):
        times = np.asarray(times, dtype=np.float64)
        if self.constant: return self.value * times, np.full(len(times), float(self.value))
        if self.anchor: return self._anchored_values(times)
        frames = np.floor(np.maximum(times, 0.) * self.hz).astype(np.int64)
        phase, frequency = np.empty(len(times)), np.empty(len(times))
        for c in np.unique(frames // CHUNK_FRAMES):
            mask = frames // CHUNK_FRAMES == c
            f, s = _chunk(self.key, int(c))
            i = frames[mask] - c * CHUNK_FRAMES
            tau = times[mask] - frames[mask] / self.hz
            delta = (f[i+1] - f[i]) * self.hz
            phase[mask] = s[i] + f[i]*tau + delta*tau*tau/2
            frequency[mask] = f[i] + delta*tau
        negative = times < 0
        if np.any(negative):
            f0 = _chunk(self.key, 0)[0][0]
            phase[negative] = f0 * times[negative]; frequency[negative] = f0
        return phase, frequency

    def _anchored_values(self, times):
        k, start, value = self.anchor
        # Linear extension is only for rounding: times a hair below the anchor boundary.
        phase = start + value * (times - k / self.hz)
        frequency = np.full(len(times), float(value))
        after = times >= k / self.hz
        # k/hz can multiply back to just below k; the boundary still belongs to k.
        frames = np.maximum(k, np.floor(times[after] * self.hz).astype(np.int64))
        chunks = (frames - k) // CHUNK_FRAMES
        positions = np.flatnonzero(after)
        for c in np.unique(chunks):
            mask = chunks == c
            f, s = _chunk(self.key, int(c))
            j = frames[mask]
            i = j - k - c * CHUNK_FRAMES
            tau = times[positions[mask]] - j / self.hz
            delta = (f[i+1] - f[i]) * self.hz
            phase[positions[mask]] = s[i] + f[i]*tau + delta*tau*tau/2
            frequency[positions[mask]] = f[i] + delta*tau
        return phase, frequency

    def frame_state(self, j):
        """Prefix sum and frequency at a boundary, without a seconds round trip."""
        if type(j) is not int or j < self.start_frame:
            raise ValueError('Frame precedes the frequency source start.')
        if self.constant: return self.value * (j / self.hz), self.value
        c, i = divmod(j - self.start_frame, CHUNK_FRAMES)
        f, s = _chunk(self.key, c)
        return float(s[i]), float(f[i])

    def at(self, times):
        phase = self._values(times)[0]
        mono = np.sin(2 * np.pi * phase)
        return np.column_stack((mono, mono)), phase, np.ones(len(times))

    def frequency_at(self, times): return self._values(times)[1]


def prefill(settings, seconds):
    source = FrequencySource(settings)
    if not source.constant:
        if source.anchor:
            _chunk(source.key, max(0, int(max(0., seconds) * source.hz) - source.start_frame) // CHUNK_FRAMES)
        else:
            _chunk(source.key, int(max(0., seconds) * source.hz) // CHUNK_FRAMES)
