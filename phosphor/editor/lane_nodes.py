"""Qt-free selection, snapping and pointer rules for automation lanes."""
from dataclasses import dataclass
from phosphor.engine.automation import GAIN_RANGE

FINE = .25


@dataclass(frozen=True)
class LaneCaps:
    continuous: bool = True
    cubic: bool = False
    step_boolean: bool = False
    note_bound: bool = False
    detents: tuple = ()
    value_range: tuple = (0., 1.)


CAPS = {'object': LaneCaps(cubic=True, value_range=GAIN_RANGE), 'clip-gain': LaneCaps(),
        'pan': LaneCaps(detents=(.5,)), 'phase': LaneCaps(), 'effect': LaneCaps(),
        'switch': LaneCaps(continuous=False, step_boolean=True), 'velocity': LaneCaps(note_bound=True)}


def drag_point(press, current, *, shift, fine, axis=None, slop=3):
    """Scale from the press and, with Shift, lock to the first axis past slop."""
    dx, dy = (b - a for a, b in zip(press, current))
    if shift and axis is None and max(abs(dx), abs(dy)) >= slop:
        axis = 'time' if abs(dx) >= abs(dy) else 'value'
    if fine: dx *= FINE; dy *= FINE
    if shift:
        if axis == 'time': dy = 0.
        elif axis == 'value': dx = 0.
    return (press[0] + dx, press[1] + dy), axis


def snap_value(value, targets, tolerance):
    nearest = min(targets, key=lambda target: abs(target - value), default=value)
    return nearest if tolerance > 0 and abs(nearest - value) <= tolerance else value


def nudge(key, shift):
    if key in ('left', 'right'): return (-1 if key == 'left' else 1, bool(shift), 0.)
    if key in ('up', 'down'): return (0, False, (.1 if shift else .01) * (1 if key == 'up' else -1))
    return None


def pick(picked, index, shift):
    return set(picked) | {index} if shift or index in picked else {index}
