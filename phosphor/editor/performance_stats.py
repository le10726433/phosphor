"""Performance HUD numbers (UI3): recent-sample percentiles and the rows the window shows.

Qt-free, so tools/check_core.py tests it without PySide6."""
from itertools import islice

import numpy as np

RECENT = 240


def _tail(values, recent):
    """The newest `recent` items (newest first), without copying a whole 4096-item deque.

    The audio thread appends to its deques while the GUI reads them; under CPython's GIL this C-level
    read cannot interleave with an append, and a RuntimeError (a mutated deque) only skips one tick."""
    try: return list(islice(reversed(values), recent))
    except TypeError: return list(values)[-recent:]  # Not reversible (a generator in a test).
    except RuntimeError: return []


def percentiles(values, recent=RECENT):
    """(p50, p95) of the last `recent` samples as floats, or None when there are none."""
    sample = _tail(values, recent)
    if not sample: return None
    p50, p95 = np.percentile(sample, (50, 95))
    return float(p50), float(p95)


def frame_stats(swap_times, now, span=1.0):
    """(fps, p95 interval in ms) over the swaps within `span` seconds of `now` (fps as the status row)."""
    recent = []
    for stamp in _tail(swap_times, len(swap_times)):  # Newest first: stop at the first older one.
        if now-stamp > span: break
        recent.append(stamp)
    recent.reverse()
    fps = (len(recent)-1)/(recent[-1]-recent[0]) if len(recent) > 1 and recent[-1] > recent[0] else 0.
    if len(recent) < 3: return fps, None
    return fps, float(np.percentile(np.diff(np.asarray(recent, dtype=float))*1000., 95))


def _pair(values):
    result = percentiles(values)
    return '—' if result is None else f'{result[0]:.1f} / {result[1]:.1f} ms'


def hud_rows(m):
    """The HUD's (label, text) rows from the Window's live timing attributes."""
    synthesis = percentiles(m['synthesis_ms'])
    block_ms = float(m['block_ms'] or 0.)
    if not m['playing'] or synthesis is None or block_ms <= 0: block = '—'
    else: block = f'{synthesis[0]:.1f} / {synthesis[1]:.1f} ms of {block_ms:.1f} ms ({round(synthesis[1]/block_ms*100)}%)'
    fps, interval = frame_stats(m['swap_times'], m['now'])
    frames = f'{fps:.0f} fps' + (f' · p95 {interval:.1f} ms' if interval is not None else '')
    return [
        ('Audio block', block),
        ('Audio write wait', _pair(m['write_wait_ms']) if m['playing'] else '—'),  # Kept from the last run.
        ('Sample prep', _pair(m['prep_ms'])),
        ('GPU upload', _pair(m['upload_ms'])),
        ('Frames', frames),
        ('Deferred frames', str(int(m['deferred_frames']))),
        ('Underruns', str(int(m['underruns']))),
        ('Hidden-line misses', '—' if m.get('hidden_misses') is None else str(int(m['hidden_misses']))),
        ('Backend', str(m['backend'] or '—')),
    ]
