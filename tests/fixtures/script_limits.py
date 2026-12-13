"""Counted Script workload shared by unit checks and quiet-machine measurements."""
from phosphor.engine import script_object as so
from phosphor.engine.script_object import ScriptCode, synced_variables


# Literal counts deliberately target the current budgets. test_script_limits tells
# the next editor to retune these if the limits or operation weights change.
LIMITS_SOURCE = '''# A bounded rippled circle, with scalar and array work near both budgets.
def coordinate(s, t, phase):
    offset = 0.0
    for k in range(124):
        offset = offset + 0.000001
    a = tau * s + t + phase
    a = a + offset
    r = 0.65 + 0.1 * cos(3 * a)
    return r * cos(a)

def x(s, t, p):
    return coordinate(s, t, 0.0)

def y(s, t, p):
    return coordinate(s, t, 1.5707963267948966)
'''


def limits_script():
    return ScriptCode(LIMITS_SOURCE, 4096, synced_variables(LIMITS_SOURCE, ()))


# Worst cases for one kind of work each, at Detail 4096, sized from the module's own limits and weights, so
# the bench's per-pose times show what one operation and one unit of array work cost on this machine.
DETAIL = 4096
_Y = 'def y(s, t, p):\n    return 0.0\n'


def _loop(first, count, body):
    return f'def x(s, t, p):\n    a = {first}\n    for k in range({count}):\n        a = {body}\n    return a\n' + _Y


def calibration_scripts():
    """{name: (ScriptCode, budget)}: each script uses most of one budget ('ops' or 'elements')."""
    ops = (so.MAX_OPS - 9) // 4  # Entry 4, range 1, output 1, y 3; each pass: 2 for the pass, 2 operations.
    plain = so.MAX_ELEMENTS // DETAIL - 2  # One add per pass, plus the first add.
    heavy = so.MAX_ELEMENTS // (DETAIL * (so.HEAVY_WEIGHT + 1))  # sin and an add per pass.
    power = so.MAX_ELEMENTS // (DETAIL * (so.POWER_WEIGHT + 1))  # ** and an add per pass.
    fill = (so.MAX_ELEMENTS - power * DETAIL * (so.POWER_WEIGHT + 1)) // DETAIL - 1  # Adds after, to the budget.
    power_source = _loop('s', power, '(a + 0.5) ** 0.9').replace(
        '    return a\n', f'    for k in range({fill}):\n        a = a + 0.001\n    return a\n', 1)
    sources = {
        'scalar_ops': (_loop('t', ops, 'a * 0.999 + 0.001'), 'ops'),
        'array_add': (_loop('s + 0.0', plain, 'a + 0.001'), 'elements'),
        'array_sin': (_loop('s', heavy, 'sin(a + 0.1)'), 'elements'),
        'array_power': (power_source, 'elements'),
    }
    return {name: (ScriptCode(source, DETAIL, ()), budget) for name, (source, budget) in sources.items()}
