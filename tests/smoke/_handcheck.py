"""Shared assertions, native input and playback probes for hand checks."""
from bisect import bisect_right
from contextlib import contextmanager
import ctypes as c
from functools import lru_cache
import os
import sys
from threading import Thread
import time

import numpy as np
from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication


checks = []


class EnvironmentSkip(Exception):
    """This machine lacks something the check needs (ffmpeg, say): report SKIP with the reason, not FAIL.
    Checks that need native macOS input or rendering still fail off the Mac (HF5)."""


def report(id, ok, detail='', status=None):
    detail = ' '.join(str(detail).splitlines())
    checks.append((id, bool(ok), detail))
    status = status or ('PASS' if ok else 'FAIL')
    print(f'HANDCHECK {id} {status} {detail}'.rstrip(), flush=True)


@contextmanager
def check(id):
    try:
        yield
    except EnvironmentSkip as error:
        report(id, True, error, status='SKIP')
    except Exception as error:
        import traceback
        frame = traceback.extract_tb(error.__traceback__)[-1]
        where = f'{os.path.basename(frame.filename)}:{frame.lineno} `{(frame.line or "").strip()[:160]}`'
        report(id, False, f'{str(error) or type(error).__name__} at {where}')
    else:
        report(id, True)


def on_primary_screen(window):
    """Open window on the primary screen: on a second screen with another scale Qt resizes it by the ratio of
    the two scales (a 1000 x 700 window at QT_SCALE_FACTOR 1.5 came up 1250 x 875 next to a 125% monitor, HF5)."""
    from PySide6.QtGui import QGuiApplication
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        window.move(screen.availableGeometry().topLeft())
        if window.windowHandle() is not None: window.windowHandle().setScreen(screen)


def finish():
    from phosphor.editor import paint_guard
    if paint_guard._reported or any(not ok for _, ok, _ in checks):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)
    raise SystemExit(0)


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(predicate, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        wait(10)
    return True


def bring_to_front(window):
    window.raise_()
    window.activateWindow()
    if not wait_until(lambda: QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive, 3000):
        raise RuntimeError('The app did not become frontmost for CoreGraphics input')


def to_screen(widget, point):
    """Undo Qt's extra scale factor around the screen origin, without applying Retina DPR."""
    point = widget.mapToGlobal(point if isinstance(point, QPoint) else point.toPoint())
    origin = widget.screen().geometry().topLeft()
    factor = float(os.environ.get('QT_SCALE_FACTOR', '1'))
    return (origin.x() + (point.x()-origin.x())*factor,
            origin.y() + (point.y()-origin.y())*factor)


class CGPoint(c.Structure):
    _fields_ = [('x', c.c_double), ('y', c.c_double)]


@lru_cache(maxsize=1)
def _cg():
    if sys.platform != 'darwin' or QGuiApplication.platformName() != 'cocoa':
        from unittest import SkipTest
        raise SkipTest('CoreGraphics input requires native macOS Qt (cocoa)')
    framework = c.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
    ref, uint = c.c_void_p, c.c_uint32
    signatures = {
        'CGEventCreateMouseEvent': (ref, [ref, uint, CGPoint, uint]),
        'CGEventCreateKeyboardEvent': (ref, [ref, c.c_uint16, c.c_bool]),
        'CGEventCreateScrollWheelEvent2': (ref, [ref, uint, uint, c.c_int32, c.c_int32, c.c_int32]),
        'CGEventSetFlags': (None, [ref, c.c_uint64]),
        'CGEventSetIntegerValueField': (None, [ref, uint, c.c_int64]),
        'CGEventPost': (None, [uint, ref]),
        'CFRelease': (None, [ref]),
    }
    for name, (restype, argtypes) in signatures.items():
        function = getattr(framework, name)
        function.restype, function.argtypes = restype, argtypes
    return framework


MODIFIERS = dict(shift=1 << 17, control=1 << 18, option=1 << 19, cmd=1 << 20, keypad=1 << 21)
KEYCODES = {name: code for code, name in enumerate('asdfhgzxcv bqweryt123465 97 80 ou ip lj k    nm')
            if name != ' '}
KEYCODES.update({'return': 36, 'escape': 53, 'delete': 51, 'left': 123,
                 'right': 124, 'down': 125, 'up': 126, 'space': 49, 'tab': 48,
                 '=': 24, '-': 27})


def _post(event, modifiers=(), fields=(), settle=True):
    cg = _cg()
    if not event:
        raise RuntimeError('CoreGraphics could not create an input event')
    try:
        flags = 0
        for name in (modifiers.split('+') if isinstance(modifiers, str) else modifiers):
            flags |= MODIFIERS[name]
        cg.CGEventSetFlags(event, flags)
        for field, value in fields:
            cg.CGEventSetIntegerValueField(event, field, value)
        cg.CGEventPost(0, event)  # kCGHIDEventTap
    finally:
        cg.CFRelease(event)
    if settle:
        wait(15)


def _mouse(event, x, y, button=0, modifiers=(), settle=True):
    fields = () if event == 5 else ((1, 1),)  # kCGMouseEventClickState
    _post(_cg().CGEventCreateMouseEvent(None, event, CGPoint(x, y), button), modifiers, fields, settle)


def mouse_move(x, y):
    _mouse(5, x, y)


def hover(menu, action):
    """Hover a menu row as a hand does. One synthetic move only highlights the row; Qt opens a
    submenu on the moves that follow. QMenu also ignores moves within a drag distance of where
    the pointer was when it opened, so put the pointer where the click was before popup()."""
    x, y = to_screen(menu, menu.actionGeometry(action).center())
    for dx in (0, 2, 4, 6):
        mouse_move(x + dx, y)
        wait(40)


def mouse_down(x, y, button='left', modifiers=()):
    event, number = {'left': (1, 0), 'right': (3, 1), 'middle': (25, 2)}[button]
    _mouse(event, x, y, number, modifiers)


def mouse_up(x, y, button='left', modifiers=()):
    event, number = {'left': (2, 0), 'right': (4, 1), 'middle': (26, 2)}[button]
    _mouse(event, x, y, number, modifiers)


def click(x, y, modifiers=()):
    mouse_move(x, y)
    mouse_down(x, y, modifiers=modifiers)
    mouse_up(x, y, modifiers=modifiers)


def drag(path, steps=8, modifiers=()):
    """Drag between successive global points, with steps events per segment."""
    path = list(path)
    x, y = path[0]
    mouse_move(x, y)
    mouse_down(x, y, modifiers=modifiers)
    try:
        for start, end in zip(path, path[1:]):
            for index in range(1, steps + 1):
                fraction = index / steps
                x, y = (a + (b-a)*fraction for a, b in zip(start, end))
                _mouse(6, x, y, modifiers=modifiers)
    finally:
        mouse_up(x, y, modifiers=modifiers)


def native_drag(path, steps=8):
    """Post a drag whose source may run a nested native drag event loop."""
    _cg()
    path = list(path)
    x, y = path[0]
    mouse_move(x, y)
    mouse_down(x, y)
    events = []
    for start, end in zip(path, path[1:]):
        for index in range(1, steps + 1):
            fraction = index / steps
            x, y = (a + (b-a)*fraction for a, b in zip(start, end))
            events.append((6, x, y))
    errors = []

    def send():
        try:
            for event in events:
                time.sleep(.04)
                _mouse(*event, settle=False)
        except Exception as error:
            errors.append(error)
        finally:
            _mouse(2, x, y, settle=False)

    worker = Thread(target=send, daemon=True)
    worker.start()
    assert wait_until(lambda: not worker.is_alive(), 5000), 'CoreGraphics drag timed out'
    if errors:
        raise errors[0]
    wait(180)


def key(keycode, modifiers=()):
    code = KEYCODES[keycode.lower()] if isinstance(keycode, str) else keycode
    if 123 <= code <= 126:
        modifiers = (*(modifiers.split('+') if isinstance(modifiers, str) else modifiers), 'keypad')
    for down in (True, False):
        _post(_cg().CGEventCreateKeyboardEvent(None, code, down), modifiers)


def scroll(dx, dy, pixels=True, phase=None, momentum=None):
    phases = dict(began=1, changed=2, ended=4, cancelled=8, stationary=16, may_begin=128)
    momenta = dict(began=1, changed=2, ended=3)
    fields = []
    if phase is not None:
        fields.append((99, phases[phase]))
    if momentum is not None:
        fields.append((123, momenta[momentum]))
    vertical, horizontal = round(dy), round(dx)
    if pixels:
        fields.extend(((96, vertical), (97, horizontal), (88, 1)))
    event = _cg().CGEventCreateScrollWheelEvent2(None, int(not pixels), 2,
                                                vertical, horizontal, 0)
    _post(event, fields=fields)


class PlaybackCapture:
    """Capture submitted blocks in memory for one playback span."""

    def __init__(self, window):
        self.audio = window.audio
        self.history = self.audio.playback
        self.blocks = []

    def __enter__(self):
        self.blocks.clear()
        self._before = self.audio.underruns if self.audio.running else 0
        self._after = None
        self._previous = vars(self.history).get('publish')
        original = self.history.publish

        def publish(start_frame, samples, submitted_at, underflow=False):
            self.blocks.append((start_frame, np.array(samples, dtype=np.float32, copy=True),
                                bool(underflow), submitted_at))
            original(start_frame, samples, submitted_at, underflow)

        self.history.publish = publish
        return self

    def __exit__(self, *exc):
        if self._previous is None:
            del self.history.publish
        else:
            self.history.publish = self._previous
        self._after = self.audio.underruns

    def samples(self):
        blocks = tuple(self.blocks)
        return np.concatenate([block[1] for block in blocks]) if blocks else np.empty((0, 2), np.float32)

    def frame_at(self, when):
        """Return the absolute start frame of the latest block submitted by the action time."""
        blocks = tuple(self.blocks)
        if not blocks:
            raise ValueError('No playback blocks captured')
        index = bisect_right([block[3] for block in blocks], when) - 1
        return blocks[max(0, index)][0]

    @property
    def underruns(self):
        counter = self.audio.underruns if self._after is None else self._after
        return max(counter - self._before, sum(block[2] for block in tuple(self.blocks)))


def click_report(samples, rate, at_frames, before_ms=200, window_ms=50):
    """Return the largest step-to-bound ratio and its destination frame per action."""
    steps = np.abs(np.diff(np.asarray(samples, dtype=np.float64), axis=0))
    before, radius = (round(ms * rate / 1000) for ms in (before_ms, window_ms))
    results = []
    for frame in at_frames:
        if frame < before or frame <= radius or frame+radius >= len(samples) or before < 2:
            raise ValueError(f'Insufficient samples around frame {frame}')
        baseline = steps[frame-before:frame-1]
        low, high = frame-radius-1, frame+radius
        around = steps[low:high]
        if not (np.isfinite(baseline).all() and np.isfinite(around).all()):
            raise ValueError(f'Non-finite samples around frame {frame}')
        bound = np.maximum(.05, 4*np.percentile(baseline, 99.9, axis=0))
        ratios = around / bound
        index, channel = np.unravel_index(ratios.argmax(), ratios.shape)
        results.append(dict(ratio=float(ratios[index, channel]), frame=int(low+index+1)))
    return results


def render_match(a, b):
    """Compare equal-length float32 renders after removing leading silence."""
    def aligned(samples):
        samples = np.asarray(samples, dtype=np.float32)
        nonzero = np.flatnonzero(np.any(samples != 0, axis=1))
        return samples[nonzero[0]:] if nonzero.size else samples

    a, b = aligned(a), aligned(b)
    if a.shape != b.shape or not (np.isfinite(a).all() and np.isfinite(b).all()):
        return False
    return bool(np.max(np.abs(a-b), initial=0) <= 1e-6)


class StallProbe:
    def __init__(self, app):
        self.timer = QTimer(app)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.longest_ms = 0.

    def _tick(self):
        now = time.perf_counter()
        self.longest_ms = max(self.longest_ms, (now-self.last) * 1000)
        self.last = now

    def __enter__(self):
        self.longest_ms = 0.
        self.last = time.perf_counter()
        self.timer.start(5)
        return self

    def __exit__(self, *exc):
        self._tick()
        self.timer.stop()
