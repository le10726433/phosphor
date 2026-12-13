"""Exact hidden-line plans ahead of the stream clock; no Qt or audio device."""
import math
import threading
import time
from collections import namedtuple
from dataclasses import replace

import numpy as np

from phosphor.engine import hidden_lines, occlusion, signal_engine as se
from phosphor.engine.composition import song_clips, song_seconds

HORIZON = 8 / 60
LATE_MARGIN = 2  # A request due sooner than this many recent build times is left to playback (see Lookahead._fill).
Note = namedtuple('Note', 'parameters composer rate count_in end')


def uses_hide(settings, composer):
    shapes = settings.shapes if composer is None else (s for c in composer[0].clips for s in c.settings.shapes)
    return any(hidden_lines.hides(s) for s in shapes)


def _requests(note, first, last):
    """(stream sample where a request is first needed, request), in stream order."""
    times = (first + np.arange(last - first)) / note.rate
    machine = note.parameters[0]
    if note.composer is None:
        clips = [(machine, times, None, np.arange(len(times)))]
    else:
        project, start = note.composer
        elapsed = times - round(note.count_in * note.rate) / note.rate
        positions = song_seconds(project, start, np.maximum(0., elapsed))
        clips = [(settings, pose, ('clip', index, clip.start), np.flatnonzero(mask))
                 for index, clip, mask, settings, offset, local, pose in song_clips(positions, project, machine)]
    pending = []
    for settings, pose, scope, indices in clips:
        frames = np.floor(pose * settings.drawing_hz).astype(np.int64)
        unique, starts = np.unique(frames, return_index=True)
        for frame, at in zip(unique, starts):
            for switches in se.frame_switches(settings, frame):
                pending.append((first + int(indices[at]), (settings, frame, switches, scope)))
    return sorted(pending, key=lambda item: item[0])


def requests(note, first, last):
    """Unique frame and sweep requests in stream order."""
    for _, request in _requests(note, first, last): yield request


def build(settings, frame, switches, composer):
    """Build an exact plan, quietly leaving failed requests to playback. True when a plan was computed."""
    def ask(settings):
        args = (int(frame), settings.drawing_hz, se.scene_shapes(settings), settings.travel_mode,
                settings.travel_speed, settings.motion_time_offset, settings.shape_redraw_count,
                settings.route_mode, settings.tempo, switches)
        if se.scene_plan.cache_has(*args, scene_stack=settings.scene_stack): return False
        se.frame_plan(settings, frame, switches)
        return True
    with occlusion.scoped(composer):
        try: return ask(settings)
        except ValueError:
            if composer is not None and settings.shape_redraw_count != 1:
                try: return ask(replace(settings, shape_redraw_count=1))
                except Exception: pass
        except Exception: pass
    return False


def prepare(settings, frame, switches, composer):
    with occlusion.scoped(composer):
        try:
            args = (int(frame), settings.drawing_hz, se.scene_shapes(settings), settings.travel_mode,
                    settings.travel_speed, settings.motion_time_offset, settings.shape_redraw_count,
                    settings.route_mode, settings.tempo, switches)
            if not se.scene_plan.cache_has(*args, scene_stack=settings.scene_stack):
                return se.fade_prepare(settings, frame, switches)
        except Exception: pass
    return False


class _Run:
    def __init__(self):
        self.slot = self.state = None
        self.thread = None
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.covered = 0
        self.build_seconds = 0.


class Lookahead:
    def __init__(self):
        self._context = None
        self._lock = threading.Lock()
        self._thread = None
        self._stopping = []
        self._local = threading.local()
        self._clock = time.perf_counter

    def _current(self):
        if self._context is None or self._context.stop.is_set(): self._context = _Run()
        return self._context

    @property
    def _slot(self):
        return None if self._context is None else self._context.slot

    @property
    def _build_seconds(self): return self._current().build_seconds

    @_build_seconds.setter
    def _build_seconds(self, value): self._current().build_seconds = value

    def note(self, note):
        with self._lock:
            run = self._current(); run.slot = note
            run.wake.set()

    @property
    def running(self):
        run = self._context
        return run is not None and run.thread is not None and run.thread.is_alive() and not run.stop.is_set()

    def start(self):
        if self.running: return
        with self._lock: run = self._current()
        self._thread = threading.Thread(target=self._run, args=(run,),
                                        name='hidden-line-lookahead', daemon=True)
        run.thread = self._thread
        self._thread.start()

    def stop(self):
        with self._lock:
            if self._context is not None:
                self._context.stop.set(); self._context.wake.set(); self._context.slot = None
            if self._thread is not None and self._thread not in self._stopping:
                self._stopping.append(self._thread)

    def wait_stopped(self, timeout=None):
        # Only Play's GUI thread waits: an old plan must finish before the borrow store is reset.
        until = None if timeout is None else time.monotonic() + timeout
        for thread in tuple(self._stopping):
            thread.join(None if until is None else max(0., until - time.monotonic()))
            if thread.is_alive(): return False
            self._stopping.remove(thread)
        return True

    def fill(self, note):
        run = getattr(self._local, 'run', None)
        self._fill(note, note.end + math.ceil(HORIZON * note.rate), run, paced=run is not None)

    def _fill(self, note, last, run=None, paced=False):
        if run is None:
            with self._lock: run = self._current()
        if run.stop.is_set(): return
        state = run.state
        same = (state is not None and state[0] is note.parameters and state[1] is note.composer
                and state[2:] == (note.rate, note.count_in))
        first = max(note.end, run.covered) if same else note.end
        if not same: run.covered = note.end
        run.state = (note.parameters, note.composer, note.rate, note.count_in)
        started = self._clock()
        for at, request in _requests(note, first, max(first, last)):
            if run.stop.is_set(): return
            with self._lock: newer = run.slot is not None and run.slot is not note
            if run.stop.is_set(): return
            if newer:
                # Keep the progress: a newer note of the same state continues from here, not from its own end
                # (Live MIDI leaves a note every 2.67 ms, faster than a dense plan is built).
                run.covered = max(run.covered, at)
                return
            now = self._clock()
            if paced and at < note.end + (now - started + LATE_MARGIN * run.build_seconds) * note.rate:
                # It would be ready only after the audio thread needs it, which then builds it itself (a miss either
                # way): build the next one in time instead, so a worker that fell behind catches up.
                continue
            prepare(*request)
            now = self._clock()
            if build(*request):
                spent = self._clock() - now
                run.build_seconds = spent if not run.build_seconds else .5 * (run.build_seconds + spent)
        if not run.stop.is_set(): run.covered = max(first, last)

    def _run(self, run):
        self._local.run = run
        compiled = False
        with occlusion.feeding():
            while not run.stop.is_set():
                run.wake.wait(); run.wake.clear()
                if run.stop.is_set(): return
                with self._lock: note, run.slot = run.slot, None
                if note is None: continue
                if not compiled:
                    occlusion.ensure_compiled()
                    if not occlusion.status()['ready']: return
                    compiled = True
                self.fill(note)

    def prime(self, parameters, composer, count_in, rate):
        self.stop()
        with self._lock: self._context = run = _Run()
        # The whole first horizon, not only the first pose frame (rule 5): a worker that starts behind the audio thread
        # in Live MIDI's 2.67 ms blocks can stay behind, because every frame it misses costs the audio thread the GIL.
        with occlusion.feeding():
            self._fill(Note(parameters, composer, rate, count_in, 0), math.ceil(HORIZON * rate), run)
