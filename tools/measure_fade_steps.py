"""Measure hidden-line plan steps, independently of continuous beam motion.

Render a tilted spinning Cube with Show, Instant, Fade and a tool-only linear
crossfade. Classify boundaries by screen-length-weighted visibility changes,
then summarize sample jumps and fixed-time, full-cycle plan distances. Classes
can overlap. Lengths use the newer pose; edge samples are 200 interval midpoints.
The normal step is Show's median within-frame step outside post-boundary windows,
pooled over offsets. Window steps have both endpoints inside the window (the
boundary jump is reported separately). Cycle phases exclude the repeated end.
"""
import _path  # noqa: F401
import argparse
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np

from phosphor.engine import occlusion
from phosphor.engine.signal_engine import Settings, Shape, _beam, frame_plan
from phosphor.engine.transforms import Param, ROTATE, SPIN, new_transform
from phosphor.storage.build_info import VERSION


RATE = 48000
POSE_HZ = 60
CLASSES = ('pose only', 'Instant change', 'Fade inside', 'Fade last', 'Fade first')
MODES = ('Show', 'Instant', 'Fade', 'Fade + crossfade')
METRICS = ('jump', 'jump_normal_steps', 'window_max_step',
           'window_max_normal_steps', 'cycle_rms', 'cycle_max')


def beam(plan, times, phase, settings):
    local, centre = _beam(plan, times, phase, None, settings)
    return local + centre


def make_plans(settings, frames):
    """Record only Instant visibility, restoring the real function on all exits."""
    records = {}
    real = occlusion.visibility
    current = 0

    def record(points, occluder, faces, edges, *args, **kwargs):
        splits = real(points, occluder, faces, edges, *args, **kwargs)
        if current in records:
            raise RuntimeError('Expected one Cube visibility call per Instant frame')
        records[current] = (np.array(edges, copy=True), splits,
                            np.array(points, copy=True))
        return splits

    plans = {}
    with patch.object(occlusion, 'visibility', record):
        instant = []
        for current in range(frames):
            instant.append(frame_plan(settings['Instant'], current))
        plans['Instant'] = instant
    if len(records) != frames:
        raise RuntimeError('Instant plan visibility was not captured for every frame')
    for mode in ('Show', 'Fade'):
        plans[mode] = [frame_plan(settings[mode], k) for k in range(frames)]
    return plans, records


def edge_weights(splits, edge, positions):
    a, b = sorted(map(int, edge))
    key = (a << 32) | b
    index = int(np.searchsorted(splits.keys, key))
    if index == len(splits.keys) or int(splits.keys[index]) != key:
        return np.ones(len(positions))
    start, end = map(int, splits.start[index:index + 2])
    interval = np.searchsorted(splits.fractions[start:end], positions, side='right')
    # start indexes fractions; each preceding edge adds one interval weight.
    slots = start + index + interval
    if isinstance(splits, occlusion.WeightedSplits):
        return splits.weights[slots]
    return 1.0 - splits.hidden[slots].astype(float)


def classify(records, frames):
    positions = (np.arange(200) + .5) / 200
    fade = [occlusion.fade_splits(tuple(records[max(0, k - j)][1]
                                       for j in (3, 2, 1, 0)))
            for k in range(frames)]
    result, lengths = [], []
    for k in range(1, frames):
        edges, _, points = records[k]
        edge_lengths = np.linalg.norm(points[edges[:, 1], :2] -
                                      points[edges[:, 0], :2], axis=1)
        changed = np.zeros(4)
        for edge, length in zip(edges, edge_lengths):
            before = edge_weights(records[k - 1][1], edge, positions)
            after = edge_weights(records[k][1], edge, positions)
            old = edge_weights(fade[k - 1], edge, positions)
            new = edge_weights(fade[k], edge, positions)
            masks = (before != after,
                     (old > 0) & (new > 0) & (old != new),
                     (old == .25) & (new == 0),
                     (old == 0) & (new == .25))
            changed += length * np.array([np.mean(m) for m in masks])
        threshold = .02 * float(edge_lengths.sum())
        result.append({name for name, value in zip(CLASSES[1:], changed)
                       if value >= threshold})
        lengths.append(dict(zip(CLASSES[1:], map(float, changed))))
    return result, lengths


def summarize(values):
    if not values:
        return dict.fromkeys(('median', 'p95', 'max'))
    a = np.asarray(values)
    return dict(zip(('median', 'p95', 'max'),
                    map(float, (np.median(a), np.percentile(a, 95), np.max(a)))))


def measure(args):
    count = int(np.ceil(args.seconds * RATE))
    times = np.arange(count) / RATE
    frame_ids = np.floor(times * POSE_HZ).astype(int)
    frames = int(frame_ids[-1]) + 1
    duration = args.crossfade_ms / 1000
    spin = new_transform(SPIN).with_param('y', Param(.25))
    tilt = new_transform(ROTATE).with_param('x', Param(25.))
    shape = Shape(solid='Cube', transforms=(spin, tilt))
    settings = {mode: Settings(sample_rate=RATE, drawing_hz=POSE_HZ,
                              shapes=(replace(shape, hidden_lines=mode != 'Show',
                                              hidden_change=mode if mode != 'Show'
                                              else 'Instant'),))
                for mode in MODES[:3]}
    plans, records = make_plans(settings, frames)
    classes, lengths = classify(records, frames)
    cuts = np.searchsorted(frame_ids, np.arange(frames + 1))
    windows = [(int(np.searchsorted(times, k / POSE_HZ)),
                int(np.searchsorted(times, k / POSE_HZ + duration)))
               for k in range(1, frames)]
    # Integer boundary sample indices determine windows; no floating modulo clock.
    away = frame_ids[1:] == frame_ids[:-1]
    for lo, hi in windows:
        away[max(0, lo - 1):max(0, hi - 1)] = False
    samples = {mode: [] for mode in MODES}
    normal = []
    cycle = {}
    phases = np.arange(1000) / 1000
    for mode in MODES[:3]:
        cycle[mode] = []
        for k in range(1, frames):
            t = np.full(1000, k / POSE_HZ)
            delta = beam(plans[mode][k], t, phases, settings[mode]) - beam(
                plans[mode][k - 1], t, phases, settings[mode])
            distances = np.linalg.norm(delta, axis=1)
            cycle[mode].append((float(np.sqrt(np.mean(distances ** 2))),
                                float(distances.max())))
    for offset in np.arange(args.offsets) / args.offsets:
        phase = args.frequency * times + offset
        rendered = {}
        for mode in MODES[:3]:
            trace = np.empty((count, 2))
            for k in range(frames):
                lo, hi = cuts[k:k + 2]
                trace[lo:hi] = beam(plans[mode][k], times[lo:hi],
                                    phase[lo:hi], settings[mode])
            rendered[mode] = trace
        trace = rendered['Fade'].copy()
        for k, (lo, hi) in enumerate(windows, 1):
            old = beam(plans['Fade'][k - 1], times[lo:hi], phase[lo:hi],
                       settings['Fade'])
            u = ((times[lo:hi] - k / POSE_HZ) / duration)[:, None]
            trace[lo:hi] = (1 - u) * old + u * rendered['Fade'][lo:hi]
        rendered[MODES[3]] = trace
        normal.extend(np.linalg.norm(np.diff(rendered['Show'], axis=0), axis=1)[away])
        for mode, trace in rendered.items():
            steps = np.linalg.norm(np.diff(trace, axis=0), axis=1)
            rows = []
            for k, (lo, hi) in enumerate(windows, 1):
                window = steps[lo:hi - 1] if hi > lo else np.array([])
                rows.append((float(steps[cuts[k] - 1]),
                             float(window.max()) if len(window) else None))
            samples[mode].append(rows)
    normal_step = float(np.median(normal))
    if not np.isfinite(normal_step) or normal_step <= 0:
        raise ValueError('No positive normal step; increase duration or reduce crossfade')
    tables = {}
    for mode in MODES:
        use_instant = mode in ('Show', 'Instant')
        relevant = {'Instant change'} if use_instant else set(CLASSES[2:])
        rows = []
        for label in CLASSES:
            chosen = [i for i, c in enumerate(classes)
                      if (not (c & relevant) if label == 'pose only'
                          else label in relevant and label in c)]
            values = {metric: [] for metric in METRICS}
            for i in chosen:
                rms, maximum = cycle['Fade' if mode == MODES[3] else mode][i]
                for offset in range(args.offsets):
                    jump, window = samples[mode][offset][i]
                    for metric, value in zip(METRICS, (jump, jump / normal_step,
                            window, None if window is None else window / normal_step,
                            rms, maximum)):
                        if value is not None:
                            values[metric].append(value)
            rows.append({'class': label, 'boundaries': len(chosen),
                         **{m: summarize(v) for m, v in values.items()}})
        tables[mode] = rows
    header = (f'phosphor {VERSION} | frequency={args.frequency:g} Hz | '
              f'offsets={args.offsets} | crossfade={args.crossfade_ms:g} ms | frames={frames}')
    return {'header': header, 'version': VERSION, 'frequency_hz': args.frequency,
            'offsets': args.offsets, 'crossfade_ms': args.crossfade_ms,
            'frames': frames, 'seconds': count / RATE, 'normal_step': normal_step,
            'tables': tables, 'boundary_class_lengths': lengths,
            'beam_sample_evaluations_per_second': {
                'without_crossfade': RATE,
                'with_crossfade': (count + sum(hi - lo for lo, hi in windows)) / (count / RATE)},
            'assumptions': __doc__}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frequency', type=float, default=97.)
    parser.add_argument('--seconds', type=float, default=4.)
    parser.add_argument('--offsets', type=int, default=8)
    parser.add_argument('--crossfade-ms', type=float, default=5.)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    if not np.isfinite(args.frequency) or args.frequency <= 0:
        parser.error('--frequency must be positive and finite')
    if not np.isfinite(args.seconds) or args.seconds <= 1 / POSE_HZ:
        parser.error('--seconds must exceed one pose frame')
    if args.offsets < 1:
        parser.error('--offsets must be at least 1')
    if not 0 < args.crossfade_ms < 1000 / POSE_HZ:
        parser.error('--crossfade-ms must be positive and shorter than one pose frame')
    result = measure(args)
    print(result['header'])
    print(f"Normal step: {result['normal_step']:.6g}; statistics are median / p95 / max.")
    print('Classes overlap; pose only means no relevant hiding class for that mode.')
    for mode, rows in result['tables'].items():
        suffix = ' (cycle distance uses Fade plans)' if mode == MODES[3] else ''
        print(f'\n{mode}{suffix}')
        print(f"{'class':16s} {'N':>4s} " + ' | '.join(METRICS))
        for row in rows:
            cells = []
            for metric in METRICS:
                cells.append(' / '.join('-' if v is None else f'{v:.6g}'
                                        for v in row[metric].values()))
            print(f"{row['class']:16s} {row['boundaries']:4d} " + ' | '.join(cells))
    cost = result['beam_sample_evaluations_per_second']
    print('\nCrossfade cost (_beam sample evaluations/s, per offset, rendering only): '
          f"without={cost['without_crossfade']:g}, with={cost['with_crossfade']:g}")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n',
                             encoding='utf-8')


if __name__ == '__main__':
    main()
