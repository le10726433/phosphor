"""Per-object transform stacks: ordered steps, each number static or time varying.

A stack runs top to bottom in the object's own space, before Size, Position
and any motion-path follow rotation. Every step is
evaluated once per pose frame (Settings.drawing_hz) at t = frame time, so it costs
nothing per sample, except Sample Noise, which displaces every output sample.

A time-varying number is an expression in the parametric-object whitelist
(function_plot.parse_expression) with these names:
- t: pose time in seconds;
- p: beats since that clock's time origin, following runtime tempo changes;
- x, y, z: the point's coordinates in object space just before this step;
- s: the point's 0-1 position along the object's route (its first visit).
Because x, y, z and s differ per point, Rotate Y = 90*y twists and Scale = 1+0.5*z
tapers. Static numbers must lie in their field's range; Scale, Shear, Translate,
Motion path, Perspective and noise results are clipped to it, angles are not.

Map is formula-only: X′, Y′ and Z′ are expressions of the same names giving the new
coordinates. All three read the point from before the step; NaN and infinity become 0,
and results are clipped to Translate's range. A formula that is just its own axis name (the default)
passes that coordinate through untouched, so a new Map step changes nothing.

Object variables (T5, 0.81.0): Shape.transform_variables, function_plot.Variables shared by
the whole stack and by Path Start and Trace. Each is evaluated once per pose frame, before the
stack (variable_values), and every step and path expression reads it by name.
"""
import ast
import unicodedata
from collections import OrderedDict, namedtuple
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import threading

import numpy as np

from phosphor.engine.function_plot import (parse_expression, FUNCTIONS, CONSTANTS, _HELPERS, Variable, MAX_VARIABLES,
                                           validate_variable, validate_variable_name, MAX_EXPRESSION_LENGTH)
from phosphor.engine.automation import gain_at, validate_points, points_document, read_points
from phosphor.engine import noise_loops
from phosphor.engine.switch_lane import validate_switch


ROTATE, SPIN, TRANSLATE, SCALE, SHEAR = 'Rotate', 'Spin', 'Translate', 'Scale', 'Shear'
OBJECT_AXES, VIEW_AXES = 'object', 'view'
AXES_KINDS = (ROTATE, SPIN)
MIRROR, MOTION_PATH, PERSPECTIVE, NOISE = 'Mirror', 'Motion path', 'Perspective', 'Noise'
MAP = 'Map'
QUANTIZE, TWIST, BEND, WAVE, SPHERIZE = 'Quantize', 'Twist', 'Bend', 'Wave', 'Spherize'
GLITCH, ATTRACTOR = 'Glitch', 'Attractor'
SUBDIVIDE, GRIDIFY, RADIAL_ARRAY = 'Subdivide', 'Gridify', 'Radial array'
KALEIDOSCOPE, ECHO, FOURIER, POINTIFY = 'Kaleidoscope', 'Echo', 'Fourier', 'Pointify'
OLD_NOISE = 'White noise'
COLOURS = ('White', 'Pink', 'Brownian', 'Custom')
RATES = ('Sample', 'Wobble')
KINDS = (
    ROTATE, SPIN, TRANSLATE, SCALE, SHEAR, MIRROR, MOTION_PATH, PERSPECTIVE, MAP, NOISE,
    TWIST, BEND, WAVE, SPHERIZE, QUANTIZE, GLITCH, ATTRACTOR,
    SUBDIVIDE, GRIDIFY, RADIAL_ARRAY, KALEIDOSCOPE, ECHO, FOURIER, POINTIFY,
)
TRANSFORM_GROUPS = (
    ('Spatial', (TRANSLATE, ROTATE, SCALE, SHEAR, MIRROR)),
    ('Motion & Camera', (SPIN, MOTION_PATH, PERSPECTIVE)),
    ('Deform', (TWIST, BEND, WAVE, SPHERIZE, ATTRACTOR)),
    ('Multiply & Topology', (SUBDIVIDE, GRIDIFY, RADIAL_ARRAY, KALEIDOSCOPE, ECHO, FOURIER)),
    ('Stylize & Custom', (POINTIFY, QUANTIZE, GLITCH, NOISE, MAP)),
)
DEFORM_NEEDS_SUBDIVIDE = frozenset((TWIST, BEND, WAVE, SPHERIZE, ATTRACTOR))
TOPOLOGY_KINDS = frozenset((SUBDIVIDE, GRIDIFY, RADIAL_ARRAY, KALEIDOSCOPE, ECHO, FOURIER))
SCENE_EXCLUDED = TOPOLOGY_KINDS | {POINTIFY}
SCENE_25_TRANSFORMS = frozenset((
    QUANTIZE, TWIST, BEND, WAVE, SPHERIZE, GLITCH, ATTRACTOR,
    SUBDIVIDE, GRIDIFY, RADIAL_ARRAY, KALEIDOSCOPE, ECHO, POINTIFY,
))
MAX_TOPOLOGY_VERTICES = 65536
MAX_TOPOLOGY_ROUTE = 131072
MAX_TRANSFORMS = 16
FOURIER_FIT = 256
FOURIER_BINS = 65  # Bins 0..64.
FOURIER_MAX_POINTS = 8192
FOURIER_CACHE_ENTRIES = 32
FOURIER_CACHE_BYTES = 64 * 2**20
EXPRESSION_NAMES = ('x', 'y', 'z', 'gx', 'gy', 'gz')  # Plus t, p and s, which parse_expression always allows.


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    default: float
    low: float
    high: float
    clip: bool = True  # Clip time-varying results to the range (angles wrap instead).
    toggle: bool = False  # On/off; never time varying.
    integer: bool = False  # Static whole number; never time varying.
    curve: bool = False  # Slider spacing for wide ranges (SliderInput curve).
    formula: bool = False  # Always an expression (Map); never static or automated.


def _axes(label, default, low, high, clip=True, curve=False):
    return tuple(Field(axis, label.format(axis.upper()), default, low, high, clip, curve=curve) for axis in 'xyz')


FIELDS = {
    ROTATE: _axes('{} (°)', 0., -180., 180., clip=False),
    SPIN: _axes('{} (rev/s)', 0., -10., 10., clip=False, curve=True),
    TRANSLATE: _axes('{}', 0., -10., 10., curve=True),
    SCALE: _axes('{} (×)', 1., -10., 10., curve=True),
    SHEAR: tuple(Field(name, label, 0., -5., 5.) for name, label in
                 (('xy', 'X by Y'), ('xz', 'X by Z'), ('yx', 'Y by X'), ('yz', 'Y by Z'), ('zx', 'Z by X'), ('zy', 'Z by Y'))),
    MIRROR: tuple(Field(axis, f'Flip {axis.upper()}', 0., 0., 1., toggle=True) for axis in 'xyz'),
    MOTION_PATH: tuple(Field(axis, f'{axis}(t)', 0., -10., 10., curve=True) for axis in 'xyz'),
    PERSPECTIVE: (Field('distance', 'Camera distance', 3., .5, 100., curve='log'),),
    NOISE: (Field('intensity', 'Intensity', .02, 0., 1., curve=True),
            Field('speed', 'Speed (steps/s)', 4., 0., 200., curve=True),
            Field('detail', 'Detail (steps)', 2., 0., 64., curve=True)),
    # Translate's range; the value is unused (formula only).
    MAP: tuple(Field(axis, f"{axis.upper()}′", 0., -10., 10., formula=True) for axis in 'xyz'),
    QUANTIZE: _axes('{} step', .1, 0., 2., curve=True),
    TWIST: (Field('x', 'X (°/unit)', 0., -720., 720., clip=False, curve=True),
            Field('y', 'Y (°/unit)', 90., -720., 720., clip=False, curve=True),
            Field('z', 'Z (°/unit)', 0., -720., 720., clip=False, curve=True)),
    BEND: (Field('x', 'X (°)', 45., -360., 360., clip=False, curve=True),
           Field('y', 'Y (°)', 0., -360., 360., clip=False, curve=True),
           Field('z', 'Z (°)', 0., -360., 360., clip=False, curve=True)),
    WAVE: (Field('amplitude', 'Amplitude', .15, 0., 2., curve=True),
           Field('frequency', 'Frequency', 2., 0., 16., curve=True),
           Field('speed', 'Speed (Hz)', 1., -20., 20., curve=True),
           Field('radial', 'Radial ripple', 0., 0., 1., toggle=True)),
    SPHERIZE: (Field('amount', 'Amount', .5, -1., 2.),
               Field('radius', 'Radius', 1., .1, 5., curve=True)),
    GLITCH: (Field('amount', 'Shift', .15, 0., 2., curve=True),
             Field('bands', 'Bands', 6., 1., 32., curve=True),
             Field('rate', 'Rate (Hz)', 8., 0., 60., curve=True)),
    ATTRACTOR: (Field('strength', 'Strength', .5, -2., 2.),
                Field('falloff', 'Falloff', 1.5, .1, 10., curve=True),
                Field('x', 'Focus X', 0., -5., 5., curve=True),
                Field('y', 'Focus Y', 0., -5., 5., curve=True),
                Field('z', 'Focus Z', 0., -5., 5., curve=True)),
    SUBDIVIDE: (Field('pieces', 'Pieces / edge', 2., 1., 16., integer=True),),
    GRIDIFY: (Field('count_x', 'Count X', 2., 1., 8., integer=True),
              Field('count_y', 'Count Y', 2., 1., 8., integer=True),
              Field('count_z', 'Count Z', 1., 1., 8., integer=True),
              Field('spacing_x', 'Spacing X', 1.2, 0., 10., curve=True),
              Field('spacing_y', 'Spacing Y', 1.2, 0., 10., curve=True),
              Field('spacing_z', 'Spacing Z', 1.2, 0., 10., curve=True)),
    RADIAL_ARRAY: (Field('count', 'Copies', 6., 1., 24., integer=True),
                   Field('radius', 'Radius', 1., 0., 10., curve=True),
                   Field('twist', 'Twist (°)', 0., -360., 360., clip=False),
                   Field('spread', 'Spread (°)', 360., 0., 360., clip=False)),
    KALEIDOSCOPE: (Field('folds', 'Folds', 6., 1., 12., integer=True),
                   Field('angle', 'Angle (°)', 0., -180., 180., clip=False)),
    ECHO: (Field('copies', 'Copies', 3., 1., 8., integer=True),
           Field('scale', 'Scale step', .8, .1, 1.5),
           Field('rotate_z', 'Rotate Z (°)', 15., -180., 180., clip=False),
           Field('offset_x', 'Offset X', 0., -2., 2., curve=True),
           Field('offset_y', 'Offset Y', 0., -2., 2., curve=True),
           Field('offset_z', 'Offset Z', -.15, -2., 2., curve=True)),
    FOURIER: (Field('harmonics', 'Harmonics', 8., 1., 64., curve=True),
              Field('whole', 'Whole route', 0., 0., 1., toggle=True)),
    POINTIFY: (Field('points', 'Points', 16., 2., 4096., curve=True),
               Field('glide', 'Glide', 0., 0., .5)),
}
HELP = {
    ROTATE: 'Object turns about its moving local axes and centre. View turns about fixed viewport axes and the original origin, X then Y then Z.',
    SPIN: 'Object spins about its moving local axes and centre in revolutions per second. View spins about fixed viewport axes and the original origin, X then Y then Z.',
    TRANSLATE: 'Moves the object in its own units (Size scales them).',
    SCALE: 'Stretches the object along each axis; negative values flip it.',
    SHEAR: 'Slants one axis by another: X by Y adds Y × amount to X.',
    MIRROR: 'Flips the object across the chosen axes.',
    MOTION_PATH: 'Moves the object along x(t), y(t), z(t), in its own units. Right-click a field for Static.',
    PERSPECTIVE: 'Shrinks far points: a camera at this distance looks down −Z (z toward the camera grows).',
    MAP: 'Moves every point to new coordinates: X′, Y′, Z′ are formulas of the point before this step (x, y, z, gx, gy, gz), t, p and s.',
    NOISE: 'Adds noise: Sample = every output sample (heard as hiss); Wobble = slow drift of the shape. Colour sets its spectrum.',
    QUANTIZE: 'Snaps coordinates to a coarse spatial grid for a stepped, bit-crushed vector look (0 = off).',
    TWIST: 'Twists the object progressively along X, Y or Z (degrees per unit). Pair with Subdivide for curved edges.',
    BEND: 'Curves the object along X, Y or Z into an arc. Pair with Subdivide for smooth low-poly bending.',
    WAVE: 'Adds a travelling sinusoidal wave or radial ripple across the vertices.',
    SPHERIZE: 'Morphs vertices smoothly toward a sphere of the given radius.',
    GLITCH: 'Divides the object into horizontal bands and jitters slices laterally at the given rate.',
    ATTRACTOR: 'Pulls (positive) or repels (negative) vertices toward a movable 3D focal point.',
    SUBDIVIDE: 'Splits every drawn edge into equal pieces so later deformers (Map, Twist, Bend, Wave) can curve straight lines.',
    GRIDIFY: 'Repeats the object in a centred X × Y × Z serpentine grid and exposes copy indices gx, gy, gz to later steps.',
    RADIAL_ARRAY: 'Arranges copies around a circle in XY with optional twist and exposes copy index gx to later steps.',
    KALEIDOSCOPE: 'Mirrors and rotates the object N times around the origin for mandala symmetry.',
    ECHO: 'Repeats decaying scaled, rotated and shifted ghost copies of the object.',
    FOURIER: ('Replaces the beam path with a smooth version built from its lowest harmonics: few give round blobs, more bring back corners.\n'
              'Whole route off: each drawn stroke between travel is fitted on its own, so an i keeps its dot. On: the whole trip is one curve.\n'
              'The cutoff shapes the path, not the audio: corner dwell, clipping and later steps still add frequencies.\n'
              'Short strokes are smoothed a little more. Put Spin and other moving steps after Fourier: before it they refit every frame.\n'
              'A Harmonics expression reads x, y, z and s as 0. No effect on builder-motion parts.'),
    POINTIFY: 'Sample-and-hold along the beam path: turns smooth lines into bright dots with optional Glide.',
}
# Motion path starts time varying, so adding one moves the object at once.
MOTION_PRESETS = {
    'Orbit': ('0.3*cos(tau*0.25*t)', '0.3*sin(tau*0.25*t)', ''),
    'Figure 8': ('0.4*sin(tau*0.2*t)', '0.2*sin(tau*0.4*t)', ''),
    'Bounce': ('', '0.4*abs(sin(tau*0.5*t)) - 0.2', ''),
    'Drift': ('0.3*sin(tau*0.07*t) + 0.1*sin(tau*0.19*t)', '0.3*sin(tau*0.05*t + 1) + 0.1*sin(tau*0.23*t)', ''),
    'Toward and away': ('', '', '0.8*sin(tau*0.25*t)'),
}
# Map starting points (manual §7 explains each). Spherize divides by the radius, so the
# origin itself gives NaN and goes to 0.
MAP_PRESETS = {
    'Spherize': ('x/sqrt(x*x + y*y + z*z)', 'y/sqrt(x*x + y*y + z*z)', 'z/sqrt(x*x + y*y + z*z)'),
    'Partial spherize': ('x + 0.5*(x/sqrt(x*x + y*y + z*z) - x)', 'y + 0.5*(y/sqrt(x*x + y*y + z*z) - y)',
                         'z + 0.5*(z/sqrt(x*x + y*y + z*z) - z)'),
    'Bulge': ('x*(1 + 0.5*exp(-4*(x*x + y*y)))', 'y*(1 + 0.5*exp(-4*(x*x + y*y)))', 'z'),
    'Wave': ('x + 0.2*sin(3*y + tau*t)', 'y', 'z'),
    'Swap X and Y': ('y', 'x', 'z'),
    'Twist': ('x*cos(2*y) - z*sin(2*y)', 'y', 'x*sin(2*y) + z*cos(2*y)'),
}


@dataclass(frozen=True)
class Param:
    value: float
    expression: str = ''  # Empty: static. Otherwise evaluated every pose frame.
    points: tuple = ()
    clock: tuple = ()  # Runtime only, in seconds per beat and offset seconds.

    def document(self):
        if not self.expression and not self.points: return self.value
        value = dict(value=self.value)
        if self.expression: value['expression'] = self.expression
        if self.points: value['points'] = points_document(self.points)
        return value

    @classmethod
    def read(cls, item, label):
        if not isinstance(item, dict): return cls(item)
        if not {'value'} < set(item) <= {'value', 'expression', 'points'}:
            raise ValueError(f'{label}: unsupported fields.')
        return cls(item['value'], item.get('expression', ''),
                   read_points(item['points'], label) if 'points' in item else ())


def validate_curve(curve):
    if not isinstance(curve, tuple) or not 2 <= len(curve) <= 32:
        raise ValueError('Noise curve needs 2–32 nodes.')
    previous = 0.
    for node in curve:
        if not isinstance(node, tuple) or len(node) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) for v in node):
            raise ValueError('Noise curve nodes must be finite frequency/gain pairs.')
        hz, db = node
        if not 20 <= hz <= 20000 or hz <= previous or not -72 <= db <= 0:
            raise ValueError('Noise curve needs increasing 20–20000 Hz and gains −72–0 dB.')
        previous = hz


@dataclass(frozen=True)
class NoiseOptions:
    """Self-contained spectrum and playback rate; preset is display metadata."""
    colour: str = 'White'
    rate: str = 'Sample'
    curve: tuple = ()
    preset: str = ''


def curve_of(options):
    return options.curve if options.colour == 'Custom' else noise_loops.BUILTINS[COLOURS.index(options.colour)]


def validate_noise(options):
    if not isinstance(options, NoiseOptions) or options.colour not in COLOURS or options.rate not in RATES:
        raise ValueError('Invalid Noise colour or rate.')
    if not isinstance(options.preset, str): raise ValueError('Invalid Noise preset name.')
    if options.colour == 'Custom': validate_curve(options.curve)
    elif options.curve != () or options.preset: raise ValueError('Only Custom Noise has a curve or preset.')


@dataclass(frozen=True)
class Transform:
    kind: str
    params: tuple = ()
    enabled: bool = True
    noise: NoiseOptions | None = None
    # On/Off lane (engine/switch_lane.py) in points; the value stays 1. Off at a pose frame
    # drops the step like enabled=False (signal_engine.posed_shapes). Saved only when automated.
    on: Param = Param(1.)
    axes: str = VIEW_AXES

    def param(self, name):
        return self.params[[field.name for field in FIELDS[self.kind]].index(name)]

    def with_param(self, name, param):
        names = [field.name for field in FIELDS[self.kind]]
        params = list(self.params); params[names.index(name)] = param
        return replace(self, params=tuple(params))

    def document(self):
        value = dict(kind=self.kind, params={field.name: param.document() for field, param in zip(FIELDS[self.kind], self.params)})
        if not self.enabled: value['enabled'] = False
        if self.on.points: value['on'] = points_document(self.on.points)
        if self.axes == OBJECT_AXES: value['axes'] = OBJECT_AXES
        if self.kind == NOISE:
            value.update(colour=self.noise.colour, rate=self.noise.rate)
            if self.noise.colour == 'Custom': value['curve'] = [list(node) for node in self.noise.curve]
            if self.noise.preset: value['preset'] = self.noise.preset
        return value

    @classmethod
    def read(cls, value, variables=()):
        """variables: the object's variable names (T5), which expressions may read."""
        if not isinstance(value, dict) or not {'kind', 'params'} <= set(value):
            raise ValueError('Transform fields are missing or unsupported.')
        kind = value['kind']
        if kind not in FIELDS: raise ValueError(f'Unknown transform {kind!r}.')
        allowed = {'kind', 'params', 'enabled', 'on'}
        if kind in AXES_KINDS: allowed.add('axes')
        options = None
        if kind == NOISE:
            allowed |= {'colour', 'rate', 'curve', 'preset'}
            if not {'colour', 'rate'} <= set(value): raise ValueError('Noise colour and rate are required.')
            curve = value.get('curve', [])
            if not isinstance(curve, list) or any(not isinstance(node, list) or len(node) != 2 for node in curve):
                raise ValueError('Invalid Noise curve.')
            options = NoiseOptions(value['colour'], value['rate'], tuple(tuple(node) for node in curve), value.get('preset', ''))
            if options.colour != 'Custom' and ('curve' in value or 'preset' in value):
                raise ValueError('Only Custom Noise has a curve or preset.')
        if not set(value) <= allowed: raise ValueError('Transform fields are unsupported.')
        params = value['params']
        names = [field.name for field in FIELDS[kind]]
        if not isinstance(params, dict) or set(params) != set(names):
            raise ValueError(f'{kind} transform values are missing or unsupported.')
        read = []
        for name in names:
            item = params[name]
            read.append(Param.read(item, f'{kind} {name}'))
        enabled = value.get('enabled', True)
        if type(enabled) is not bool: raise ValueError('Transform enabled must be true or false.')
        on = Param(1., '', read_points(value['on'], f'{kind} On/Off')) if 'on' in value else Param(1.)
        transform = cls(kind, tuple(read), enabled, options, on, value.get('axes', VIEW_AXES))
        validate_transform(transform, tuple(variables))
        return transform


def new_transform(kind, axes=VIEW_AXES):
    params = tuple(Param(field.default, field.name if field.formula else '') for field in FIELDS[kind])
    transform = Transform(kind, params, noise=NoiseOptions() if kind == NOISE else None, axes=axes)
    if kind == MOTION_PATH: transform = with_motion_preset(transform, 'Orbit')
    return transform


RESTING_TILT_DEGREES = math.degrees(.40)


def resting_tilt_step():
    """Explicit equivalent of the resting pitch used before scene version 17."""
    return Transform(ROTATE, (Param(RESTING_TILT_DEGREES), Param(0.), Param(0.)))


def used_resting_tilt(solid):
    from phosphor.engine.solids import PLATONIC_SOLIDS
    from phosphor.engine.model_object import MODEL_OBJECT
    return solid in (*PLATONIC_SOLIDS, 'Octant sphere', MODEL_OBJECT)


def with_map_preset(transform, name):
    return replace(transform, params=tuple(Param(0., text) for text in MAP_PRESETS[name]))


def is_identity(field, param):
    """A Map formula that is just its own axis name: the coordinate passes through."""
    return field.formula and param.expression.strip() == field.name and not param.points


def with_motion_preset(transform, name):
    for field, expression in zip(FIELDS[MOTION_PATH], MOTION_PRESETS[name]):
        transform = transform.with_param(field.name, replace(transform.param(field.name), expression=expression))  # Keeps a lane.
    return transform


def field_label(kind, field):
    return f'{kind} {field.label}'


@lru_cache(maxsize=512)
def compiled_expression(text, label='expression', names=()):
    """names: the object's variables (T5), readable next to x, y, z, t, p and s."""
    return parse_expression(text, EXPRESSION_NAMES + tuple(names), label)


def validate_transform(transform, names=()):
    if not isinstance(transform, Transform) or transform.kind not in FIELDS:
        raise ValueError('Unknown transform.')
    fields = FIELDS[transform.kind]
    if transform.axes not in (OBJECT_AXES, VIEW_AXES) or (transform.kind not in AXES_KINDS and transform.axes != VIEW_AXES):
        raise ValueError('Invalid transform axes.')
    if transform.kind == NOISE: validate_noise(transform.noise)
    elif transform.noise is not None: raise ValueError('Noise options require a Noise transform.')
    if not isinstance(transform.params, tuple) or len(transform.params) != len(fields) or type(transform.enabled) is not bool:
        raise ValueError(f'{transform.kind} transform values are missing.')
    if not isinstance(transform.on, Param) or transform.on.value != 1 or transform.on.expression:
        raise ValueError(f'{transform.kind} On/Off must be a lane only.')
    validate_switch(transform.on.points, f'{transform.kind} On/Off')
    for field, param in zip(fields, transform.params):
        label = field_label(transform.kind, field)
        if not isinstance(param, Param) or isinstance(param.value, bool) or not isinstance(param.value, (int, float)) or not math.isfinite(param.value):
            raise ValueError(f'{label} must be a finite number.')
        if not field.low <= param.value <= field.high:
            raise ValueError(f'{label} must be between {field.low:g} and {field.high:g}.')
        if not isinstance(param.expression, str): raise ValueError(f'{label}: invalid expression.')
        validate_points(param.points, label)
        if param.points and (field.toggle or field.integer or field.formula): raise ValueError(f'{label} cannot be automated.')
        if field.formula and not param.expression.strip(): raise ValueError(f'{label} needs a formula.')
        if param.expression:
            if field.toggle or field.integer: raise ValueError(f'{label} cannot be time varying.')
            compiled_expression(param.expression, label, names)
        if field.toggle and param.value not in (0, 1): raise ValueError(f'{label} must be on or off.')
        if field.integer and param.value != int(param.value): raise ValueError(f'{label} must be a whole number.')


@lru_cache(maxsize=256)
def validate_stack(stack, variables=()):
    """variables: the object's (already validated) transform_variables, which expressions may read."""
    # A migrated full pre-17 stack needs one extra slot for its explicit pitch.
    limit = MAX_TRANSFORMS + (1 if isinstance(stack, tuple) and stack and stack[0] == resting_tilt_step() else 0)
    if not isinstance(stack, tuple) or len(stack) > limit:
        raise ValueError(f'Use at most {MAX_TRANSFORMS} transforms per object.')
    names = variable_names(variables)
    for transform in stack:
        validate_transform(transform, names)
        if transform.kind == NOISE: noise_loops.request(curve_of(transform.noise))
    # Report runtime errors (1/0 constants) before playback, as parametric objects do.
    probe = np.array([[0., 0., 0.], [.5, -.25, .1], [-1., 1., -.5]])
    apply_stack(probe, stack, 0.25, np.array([0., .5, 1.]), probe=True, values=variable_values(variables, 0.25))


def active(stack):
    return tuple(transform for transform in stack if transform.enabled)


def stack_varies_with_time(stack):
    """Whether an outline needs a fresh pose as its clock advances."""
    for step in active(stack):
        if step.on.points or any(p.expression or p.points for p in step.params):
            return True
        if step.kind == SPIN and any(p.value for p in step.params):
            return True
        if step.kind in (WAVE, NOISE) and step.param('speed').value:
            return True
        if step.kind == GLITCH and step.param('rate').value:
            return True
    return False


def has_noise(stack):
    return any(transform.kind == NOISE and transform.noise.rate == 'Sample' for transform in active(stack))


def uses_position(stack, names=()):
    """Whether any time-varying number reads s (route positions are then worth computing).
    names: the object's variable names (T5).

    Decided from the compiled expression's names, not the text: sin, cos and sqrt contain
    the letter s but do not read s."""
    return any(transform.kind == NOISE and transform.noise.rate == 'Wobble' or
               any(param.expression and 's' in compiled_expression(param.expression, 'expression', tuple(names)).co_names
                   for param in transform.params) for transform in active(stack))


_BASE_NAMESPACE = {'__builtins__': {}, **FUNCTIONS, **CONSTANTS, **_HELPERS}
_PROBE_POINT = np.zeros((1, 3))


def _clean_scalar(value, field):
    if math.isnan(value): value = 0.
    elif math.isinf(value): value = 0. if field.formula else (field.high if value > 0 else field.low)
    if field.clip:
        if value < field.low: value = field.low
        elif value > field.high: value = field.high
    return value


def _expr_namespace(t, points, s, tempo, values, t_arr=None, p_arr=None, s_arr=None, grid_indices=None):
    count = len(points)
    ns = dict(_BASE_NAMESPACE)
    if values: ns.update(values)
    ns['t'] = np.full(count, float(t)) if t_arr is None else t_arr
    if p_arr is None:
        beats = tempo.beats(float(t)) if hasattr(tempo, 'beats') else float(t) * tempo / 60.
        p_arr = np.full(count, beats)
    ns['p'] = p_arr
    ns['s'] = (np.zeros(count) if s is None else s) if s_arr is None else s_arr
    ns['x'] = points[:, 0]; ns['y'] = points[:, 1]; ns['z'] = points[:, 2]
    if grid_indices is None:
        zeros = np.zeros(count)
        ns['gx'] = zeros; ns['gy'] = zeros; ns['gz'] = zeros
    else:
        ns['gx'], ns['gy'], ns['gz'] = grid_indices
    return ns


def _value(field, param, t, points, s, label, tempo=120., values=None, namespace=None, names=None):
    """values: {name: value} of the object's variables at t (variable_values), or None."""
    if not param.expression:
        if not param.points: return float(param.value)
        return _clean_scalar(float(param.value) * float(gain_at(param.points, param.clock, t)), field)
    count = len(points)
    if namespace is None: namespace = _expr_namespace(t, points, s, tempo, values)
    if names is None: names = tuple(values) if values else ()
    with np.errstate(all='ignore'):
        try: value = eval(compiled_expression(param.expression, label, names), namespace)
        except (ArithmeticError, ValueError, TypeError) as error: raise ValueError(f'{label}: {error}') from None
        if param.points:
            gain = float(gain_at(param.points, param.clock, t))
            value = np.asarray(value, dtype=float) * gain if np.ndim(value) > 0 else float(value) * gain
    if np.ndim(value) == 0:
        cleaned = _clean_scalar(float(value), field)
        return np.full(count, cleaned) if field.formula else cleaned
    value = np.asarray(value, dtype=float)
    if value.ndim > 1 or len(value) != count:
        raise ValueError(f'{label}: expression must give one value per point.')
    # Map sends every non-finite result to 0 (1/x at x = 0 must not pin the beam to an edge).
    value = np.nan_to_num(value, nan=0.,
                          posinf=0. if field.formula else field.high, neginf=0. if field.formula else field.low)
    return np.clip(value, field.low, field.high) if field.clip else value


_POINT_NAMES = frozenset(('x', 'y', 'z', 's', 'gx', 'gy', 'gz'))


def _reads_point(param, names=()):
    """Whether a field's expression differs per point (reads a coordinate, s or a grid index)."""
    return bool(param.expression) and not _POINT_NAMES.isdisjoint(
        compiled_expression(param.expression, 'expression', tuple(names)).co_names)


def _rotate(points, axis, degrees):
    if np.ndim(degrees) == 0 and degrees == 0: return points
    a = np.deg2rad(degrees); c, s = np.cos(a), np.sin(a)
    x, y, z = points[:, 0], points[:, 1], points[:, 2]
    if axis == 0: return np.column_stack((x, c*y - s*z, s*y + c*z))
    if axis == 1: return np.column_stack((c*x + s*z, y, -s*x + c*z))
    return np.column_stack((c*x - s*y, s*x + c*y, z))


def _bend(points, axis, degrees):
    if np.ndim(degrees) == 0 and abs(degrees) < 1e-9: return points
    rad = np.deg2rad(degrees)
    x, y, z = points[:, 0], points[:, 1], points[:, 2]
    if axis == 0:
        theta = rad * x
        safe = np.where(np.abs(rad) > 1e-6, rad, 1.0)
        r = 1.0 / safe - y
        nx = np.where(np.abs(rad) > 1e-6, r * np.sin(theta), x)
        ny = np.where(np.abs(rad) > 1e-6, 1.0 / safe - r * np.cos(theta), y)
        return np.column_stack((nx, ny, z))
    if axis == 1:
        theta = rad * y
        safe = np.where(np.abs(rad) > 1e-6, rad, 1.0)
        r = 1.0 / safe - x
        ny = np.where(np.abs(rad) > 1e-6, r * np.sin(theta), y)
        nx = np.where(np.abs(rad) > 1e-6, 1.0 / safe - r * np.cos(theta), x)
        return np.column_stack((nx, ny, z))
    theta = rad * z
    safe = np.where(np.abs(rad) > 1e-6, rad, 1.0)
    r = 1.0 / safe - y
    nz = np.where(np.abs(rad) > 1e-6, r * np.sin(theta), z)
    ny = np.where(np.abs(rad) > 1e-6, 1.0 / safe - r * np.cos(theta), y)
    return np.column_stack((x, ny, nz))


LINEAR_KINDS = frozenset((ROTATE, SPIN, TRANSLATE, MOTION_PATH, SCALE, SHEAR, MIRROR))


def apply_scene_stack(points, steps, t, s=None, tempo=120.):
    """A scene stack (RX2) on world points: (points, noise intensity or None).

    The leading run of linear steps whose values are one number per pose frame (no x, y, z, s or
    grid index) is affine, so it is folded into one matrix found from four probe points and
    applied in a single multiply; the remaining steps run as usual from that run's frame. Equal to
    apply_stack up to floating-point rounding, without its per-point work for the folded steps."""
    points = np.asarray(points, dtype=float).reshape(-1, 3)
    steps = active(steps)
    split = 0
    while (split < len(steps) and steps[split].kind in LINEAR_KINDS
           and not any(_reads_point(param) for param in steps[split].params)):
        split += 1
    if not split: return apply_stack(points, steps, t, s, tempo)
    matrix, offset, frame = _affine(steps[:split], float(t), tempo)
    points = points @ matrix.T + offset
    if split == len(steps): return points, None
    return apply_stack(points, steps[split:], t, s, tempo, frame=frame)


def _rotation(angles, intrinsic):
    """The matrix of _rotate's X, Y, Z turns (degrees): extrinsic Rz·Ry·Rx, or intrinsic Rx·Ry·Rz."""
    result = np.eye(3)
    for axis, degrees in enumerate(angles):
        if degrees == 0: continue
        a = math.radians(degrees); c, s = math.cos(a), math.sin(a)
        turn = (np.array([[1., 0, 0], [0, c, -s], [0, s, c]]) if axis == 0 else
                np.array([[c, 0, s], [0, 1., 0], [-s, 0, c]]) if axis == 1 else
                np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.]]))
        result = result @ turn if intrinsic else turn @ result
    return result


def _affine(steps, t, tempo):
    """(A, b, frame) with p' = A p + b for linear steps whose values are one number per pose frame,
    and the frame apply_stack would leave (origin, Q)."""
    A, b, o, Q = np.eye(3), np.zeros(3), np.zeros(3), np.eye(3)
    for transform in steps:
        values = [float(np.ravel(v)[0]) if np.ndim(v) else float(v)
                  for v in (_value(field, param, t, _PROBE_POINT, None, field_label(transform.kind, field), tempo)
                            for field, param in zip(FIELDS[transform.kind], transform.params))]
        kind = transform.kind
        if kind in (TRANSLATE, MOTION_PATH):
            shift = np.array(values); b = b + shift; o = o + shift; continue
        if kind in AXES_KINDS:
            angles = values if kind == ROTATE else [360.*spin*t for spin in values]
            if transform.axes == OBJECT_AXES:
                turn = _rotation(angles, True); world = Q @ turn @ Q.T
                A, b, Q = world @ A, world @ (b - o) + o, Q @ turn
            else:
                turn = _rotation(angles, False)
                A, b, o, Q = turn @ A, turn @ b, turn @ o, turn @ Q
            continue
        if kind == SCALE: linear = np.diag(values)
        elif kind == MIRROR: linear = np.diag([-1. if flip else 1. for flip in values])
        else:  # SHEAR
            xy, xz, yx, yz, zx, zy = values
            linear = np.array([[1., xy, xz], [yx, 1., yz], [zx, zy, 1.]])
        A, b, o = linear @ A, linear @ b, linear @ o
    return A, b, [o, Q]


def apply_stack(points, stack, t, s=None, tempo=120., probe=False, values=None, grid_indices=None, frame=None, frame_out=None):
    """(N, 3) object-space points -> (posed (N, 3) points, noise intensity (N,) or None).
    values: the object's variables at t (variable_values), evaluated once before the stack."""
    points = np.array(points, dtype=float).reshape(-1, 3)
    o, Q = (np.zeros(3), np.eye(3)) if frame is None else frame
    noise = None
    variables = values
    names = tuple(variables) if variables else ()
    t_float = float(t)
    count = len(points)
    t_arr = p_arr = s_arr = None
    for transform in active(stack):
        fields = FIELDS[transform.kind]
        ns = None
        if any(param.expression and not is_identity(field, param) for field, param in zip(fields, transform.params)):
            if t_arr is None:
                t_arr = np.full(count, t_float)
                beats = tempo.beats(t_float) if hasattr(tempo, 'beats') else t_float * tempo / 60.
                p_arr = np.full(count, beats)
                s_arr = np.zeros(count) if s is None else s
            ns = _expr_namespace(t_float, points, s, tempo, variables, t_arr, p_arr, s_arr, grid_indices)
        values = [None if is_identity(field, param) else _value(field, param, t_float, points, s, field_label(transform.kind, field), tempo, variables, ns, names)
                  for field, param in zip(fields, transform.params)]
        kind = transform.kind
        # The frame moves only when the step is the same for every point: a value that reads x, y, z,
        # s or a grid index differs per point (t, p and variables are one value per pose frame, even
        # though expressions return them as arrays). fv: those values as numbers.
        scalar = (not any(_reads_point(param, names) for param in transform.params)
                  and all(np.ndim(v) == 0 or np.size(v) for v in values))
        fv = [v if np.ndim(v) == 0 else float(np.ravel(v)[0]) for v in values] if scalar else values
        if kind in TOPOLOGY_KINDS or kind == POINTIFY:
            continue
        if kind == MAP:
            # Every axis reads the points from before the step; identity axes stay untouched.
            if any(value is not None for value in values):
                points = np.column_stack([points[:, axis] if value is None else value for axis, value in enumerate(values)])
        elif kind in AXES_KINDS:
            angles = values if kind == ROTATE else [360.*spin*t_float for spin in values]
            if transform.axes == OBJECT_AXES:
                local = (points - o) @ Q
                for axis in (2, 1, 0): local = _rotate(local, axis, angles[axis])
                points = o + local @ Q.T
                if scalar:
                    fangles = fv if kind == ROTATE else [360.*spin*t_float for spin in fv]
                    M = np.eye(3)
                    for axis in (2, 1, 0): M = _rotate(M, axis, fangles[axis])
                    Q = Q @ M.T
            else:
                for axis, degrees in enumerate(angles): points = _rotate(points, axis, degrees)
                if scalar:
                    for axis, degrees in enumerate(fv if kind == ROTATE else [360.*spin*t_float for spin in fv]):
                        o = _rotate(o[None], axis, degrees)[0]
                        Q = _rotate(Q.T, axis, degrees).T
        elif kind in (TRANSLATE, MOTION_PATH):
            if scalar: o = o + np.array(fv, dtype=float)
            if all(np.ndim(v) == 0 for v in values): points = points + np.array(values, dtype=float)
            else: points = points + np.column_stack([np.broadcast_to(v, (count,)) for v in values])
        elif kind == SCALE:
            if scalar: o = o * np.array(fv, dtype=float)
            if all(np.ndim(v) == 0 for v in values): points = points * np.array(values, dtype=float)
            else: points = points * np.column_stack([np.broadcast_to(v, (count,)) for v in values])
        elif kind == SHEAR:
            xy, xz, yx, yz, zx, zy = values
            x, y, z = points[:, 0], points[:, 1], points[:, 2]
            points = np.column_stack((x + xy*y + xz*z, y + yx*x + yz*z, z + zx*x + zy*y))
            if scalar:
                xy, xz, yx, yz, zx, zy = fv; x, y, z = o
                o = np.array((x + xy*y + xz*z, y + yx*x + yz*z, z + zx*x + zy*y))
        elif kind == MIRROR:
            points = points * np.array([-1. if flip else 1. for flip in values])
            if scalar: o = o * np.array([-1. if flip else 1. for flip in fv])
        elif kind == PERSPECTIVE:
            distance = values[0]
            factor = distance / np.maximum(distance - points[:, 2], .05*distance)
            points = np.column_stack((points[:, 0]*factor, points[:, 1]*factor, points[:, 2]))
        elif kind == QUANTIZE:
            cols = []
            for axis, step in enumerate(values):
                coord = points[:, axis]
                if np.ndim(step) == 0:
                    cols.append(np.round(coord / step) * step if step > 1e-9 else coord)
                else:
                    safe = np.where(step > 1e-9, step, 1.0)
                    cols.append(np.where(step > 1e-9, np.round(coord / safe) * safe, coord))
            points = np.column_stack(cols)
        elif kind == TWIST:
            for axis, deg_per_unit in enumerate(values):
                if np.ndim(deg_per_unit) == 0 and deg_per_unit == 0: continue
                points = _rotate(points, axis, deg_per_unit * points[:, axis])
        elif kind == BEND:
            for axis, deg in enumerate(values): points = _bend(points, axis, deg)
        elif kind == WAVE:
            amp, freq, speed, radial = values
            if radial:
                r = np.linalg.norm(points, axis=1)
                offset = amp * np.sin(2. * np.pi * (freq * r - speed * t_float))
                scale = np.where(r > 1e-9, 1. + offset / np.maximum(r, 1e-9), 1.)
                points = points * scale[:, None]
            else:
                shift = amp * np.sin(2. * np.pi * (freq * points[:, 1] + speed * t_float))
                points = np.column_stack((points[:, 0] + shift, points[:, 1], points[:, 2]))
        elif kind == SPHERIZE:
            amount, radius = values
            r = np.linalg.norm(points, axis=1)
            rad = radius if np.ndim(radius) == 0 else np.asarray(radius)[:, None]
            target = np.where(r[:, None] > 1e-9, points / np.maximum(r[:, None], 1e-9) * rad, 0.)
            amt = amount if np.ndim(amount) == 0 else np.asarray(amount)[:, None]
            points = points + amt * (target - points)
        elif kind == GLITCH:
            amt, bands, rate = values
            b = np.maximum(1.0, bands)
            band_idx = np.floor((points[:, 1] + 1.0) * 0.5 * b).astype(np.int64)
            tick = np.floor(t_float * np.maximum(0.0, rate)).astype(np.int64)
            h = ((band_idx * 374761393 + tick * 668265263) ^ 0x5BF03635) & 0xFFFFFFFF
            h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
            h = h ^ (h >> 16)
            jitter = ((h / 2147483647.5) - 1.0) * amt
            points = np.column_stack((points[:, 0] + jitter, points[:, 1], points[:, 2]))
        elif kind == ATTRACTOR:
            strength, falloff, fx, fy, fz = values
            focus = np.column_stack([np.broadcast_to(v, (count,)) for v in (fx, fy, fz)])
            delta = focus - points
            dist = np.linalg.norm(delta, axis=1)
            pull = strength * np.exp(-falloff * dist)
            points = points + delta * (pull[:, None] if np.ndim(pull) > 0 else pull)
        elif kind == NOISE:
            intensity = np.broadcast_to(values[0], (count,)).astype(float)
            if transform.noise.rate == 'Sample':
                noise = intensity if noise is None else noise + intensity
            else:
                # Export and the editor wait for the loop. The realtime audio thread never blocks
                # (audit P10): it draws this step unwobbled until the worker has built the loop,
                # and noise_loops.missed() keeps scene_plan from caching that fallback pose.
                realtime = noise_loops.realtime()
                table = noise_loops.get(curve_of(transform.noise), wait=not probe and not realtime)
                if table is None:
                    if realtime and not probe: noise_loops.missed()
                    continue
                position = np.zeros(count) if s is None else np.asarray(s)
                base, detail = t_float*values[1], values[2]
                shift = np.array([0, noise_loops.N//2, noise_loops.N//4])[:, None]  # x, y, z
                first, second = _loop_value(table, np.stack(np.broadcast_arrays(
                    base+shift+position*detail, base+shift+(position-1)*detail)))
                points = points + (intensity*(first + position*(second-first))).T
    if isinstance(frame_out, list): frame_out[:] = [o, Q]
    return points, noise


def has_topology(stack):
    return any(t.kind in TOPOLOGY_KINDS for t in active(stack))


def pointify_params(stack, t, tempo=120., values=None):
    """(points_count, glide) of the last active Pointify step in stack, or None."""
    step = next((tr for tr in reversed(active(stack)) if tr.kind == POINTIFY), None)
    if step is None: return None
    fields = FIELDS[POINTIFY]
    t_float = float(t)
    ns = _expr_namespace(t_float, _PROBE_POINT, None, tempo, values) if any(p.expression for p in step.params) else None
    names = tuple(values) if values else ()
    pts_v = _value(fields[0], step.params[0], t_float, _PROBE_POINT, None, field_label(POINTIFY, fields[0]), tempo, values, ns, names)
    glide_v = _value(fields[1], step.params[1], t_float, _PROBE_POINT, None, field_label(POINTIFY, fields[1]), tempo, values, ns, names)
    pts = float(pts_v) if np.ndim(pts_v) == 0 else float(pts_v.flat[0])
    glide = float(glide_v) if np.ndim(glide_v) == 0 else float(glide_v.flat[0])
    return max(2, int(round(pts))), min(max(glide, 0.), 0.5)


def pointify_phase(phase, count, glide=0.0):
    """Snap 0..1 phase to `count` equally spaced dots with optional linear glide (0..0.5)."""
    scaled = phase * count
    cell = np.floor(scaled)
    frac = scaled - cell
    if glide <= 1e-6:
        return np.mod(cell, count) / count
    hold = 1.0 - glide
    ramp = np.where(frac > hold, (frac - hold) / glide, 0.0)
    return np.mod(cell + ramp, count) / count


def _subdivide_geometry(points, route, edges, connectors, noise, pieces):
    pieces = int(pieces)
    if pieces <= 1 or len(route) < 2:
        return points, route, edges, connectors, noise
    jumps = connector_steps(route, connectors)
    n_steps = len(route) - 1
    new_pts = list(points)
    new_noise = list(noise) if noise is not None else None
    new_route = [int(route[0])]
    drawn, joins = [], []
    edge_cache = {}
    for step_i in range(n_steps):
        a, b = int(route[step_i]), int(route[step_i + 1])
        if jumps[step_i] or a == b:
            new_route.append(b)
            joins.append((a, b))
            continue
        key = (a, b) if a < b else (b, a)
        mids = edge_cache.get(key)
        if mids is None:
            pa, pb = points[a], points[b]
            mids = []
            for k in range(1, pieces):
                f = k / pieces
                idx = len(new_pts)
                new_pts.append(pa + f * (pb - pa))
                if new_noise is not None:
                    new_noise.append(noise[a] + f * (noise[b] - noise[a]))
                mids.append(idx)
            edge_cache[key] = mids
        chain = mids if a < b else mids[::-1]
        prev = a
        for m in chain:
            new_route.append(m); drawn.append((prev, m)); prev = m
        new_route.append(b); drawn.append((prev, b))
    if len(new_pts) > MAX_TOPOLOGY_VERTICES or len(new_route) > MAX_TOPOLOGY_ROUTE:
        raise ValueError('Subdivide exceeds the point/route detail budget.')
    pts_arr = np.asarray(new_pts, dtype=float)
    route_arr = np.asarray(new_route, dtype=int)
    joins_arr = np.asarray(joins, dtype=int).reshape(-1, 2) if joins else np.empty((0, 2), dtype=int)
    edges_arr = np.asarray(drawn + joins, dtype=int).reshape(-1, 2) if (drawn or joins) else np.empty((0, 2), dtype=int)
    noise_arr = np.asarray(new_noise, dtype=float) if new_noise is not None else None
    return pts_arr, route_arr, edges_arr, joins_arr, noise_arr


FourierFit = namedtuple('FourierFit', 'bins lengths closed degenerate fitted starts anchor dist route_keep '
                                      'closed_route vertex_count')
_fourier_fits, _fourier_outputs = OrderedDict(), OrderedDict()
_fourier_fit_sizes, _fourier_output_sizes = {}, {}
_fourier_fit_bytes, _fourier_output_bytes = [0], [0]
_fourier_lock = threading.Lock()
_fourier_stats = [0, 0, 0, 0]  # fit hits, fit misses, output hits, output misses.


def fourier_sizing_harmonics(param):
    """Harmonic count the output sizes are chosen from; sizes never depend on the instantaneous value."""
    if param.expression:
        return 64
    if param.points:
        peak = max(max(node[1], *node[3:]) if len(node) > 3 else node[1] for node in param.points)
        harmonics = param.value * peak
    else:
        harmonics = param.value
    return int(min(64, max(1, math.ceil(harmonics))))


def fourier_fit(points, route, connectors, whole):
    """Resample every drawn stroke at 256 arc-length samples and keep its lowest 65 harmonics."""
    p = np.asarray(points, dtype=float).reshape(-1, 3)
    route = np.asarray(route, dtype=np.int64)
    if len(route) < 2:
        return None
    if not np.isfinite(p).all():
        raise ValueError('Fourier needs finite points.')
    jumps = np.zeros(len(route) - 1, dtype=bool) if whole else connector_steps(route, connectors)
    closed_route = bool(route[0] == route[-1])
    if not whole and closed_route and jumps.any() and (~jumps).any():
        # Start the first stroke at a travel step so a stroke across route[0] stays whole.
        previous = np.roll(jumps, 1)
        c = int(np.flatnonzero(previous & ~jumps)[0])
        body = route[:-1]
        route = np.r_[np.roll(body, -c), body[c]]
        jumps = np.roll(jumps, -c)
    drawn = ~jumps
    starts_mask = drawn & ~np.r_[False, drawn[:-1]]
    ends_mask = drawn & ~np.r_[drawn[1:], False]
    a = np.flatnonzero(starts_mask).astype(np.int64)
    b = np.flatnonzero(ends_mask).astype(np.int64) + 1
    if not len(a):
        return None
    segment = np.linalg.norm(np.diff(p[route], axis=0), axis=1)
    dist = np.r_[0., np.cumsum(np.where(jumps, 1., segment))]
    keep = np.r_[True, np.diff(dist) > 0]
    dist_k = dist[keep]
    route_keep = route[keep]
    starts = dist[a]
    lengths = dist[b] - dist[a]
    first, last = p[route[a]], p[route[b]]
    degenerate = lengths <= 1e-12
    closed = ~degenerate & (np.linalg.norm(first - last, axis=1)
                            <= 1e-9 * np.maximum(lengths, 1e-12))
    anchor = first
    fitted = np.full(len(starts), -1, dtype=np.int64)
    live = np.flatnonzero(~degenerate)
    if len(live):
        phase = np.arange(FOURIER_FIT, dtype=float) / FOURIER_FIT
        frac = np.where(closed[live, None], phase[None, :], 1. - np.abs(2. * phase[None, :] - 1.))
        query = (starts[live, None] + frac * lengths[live, None]).ravel()
        samples = np.column_stack([np.interp(query, dist_k, p[route_keep, axis]) for axis in range(3)])
        bins = np.fft.rfft(samples.reshape(len(live), FOURIER_FIT, 3), axis=1)[:, :FOURIER_BINS]
        fitted[live] = np.arange(len(live), dtype=np.int64)
    else:
        bins = np.zeros((0, FOURIER_BINS, 3), dtype=complex)
    return FourierFit(bins, lengths, closed, degenerate, fitted, starts, anchor, dist_k, route_keep,
                      closed_route, len(p))


def _floor_pow2(values):
    _, exponent = np.frexp(values)
    return np.left_shift(np.int64(1), (exponent - 1).astype(np.int64))


def fourier_sizes(fit, h_s, whole):
    """Output vertex count per stroke: a power of two rounded down, proportional to the stroke's length
    (Whole route: min(P, max(64, 8 H_s)), not rounded). Degenerate strokes get 0 (one vertex)."""
    count = len(fit.lengths)
    sizes = np.zeros(count, dtype=np.int64)
    budget = int(min(32 * h_s + 2 * fit.vertex_count, FOURIER_MAX_POINTS))
    if whole and count == 1:
        sizes[0] = min(budget, max(64, 8 * h_s))
        return sizes
    live = ~fit.degenerate
    total = float(fit.lengths[live].sum()) if live.any() else 0.
    if total > 0.:
        want = budget * fit.lengths[live] / total
        sizes[live] = _floor_pow2(np.clip(want, 8, max(32, 8 * h_s)))
    return sizes


def fourier_rebuild(fit, sizes, harmonics):
    """Rebuild the fitted strokes from their lowest harmonics, one irfft per size group."""
    sizes = np.asarray(sizes, dtype=np.int64)
    H = float(harmonics)
    index = np.arange(FOURIER_BINS, dtype=np.int64)
    weights = (index <= int(np.floor(H))).astype(float)
    edge = int(np.floor(H)) + 1
    if edge < FOURIER_BINS:
        weights[edge] = H - np.floor(H)
    count = len(fit.lengths)
    counts = np.ones(count, dtype=np.int64)
    live = fit.fitted >= 0
    counts[live] = sizes[live] + (~fit.closed[live]).astype(np.int64)
    offsets = np.r_[np.int64(0), np.cumsum(counts)[:-1]].astype(np.int64)
    out = np.empty((int(counts.sum()), 3), dtype=float)
    query = np.empty(len(out), dtype=float)
    live_index = np.flatnonzero(live).astype(np.int64)
    if len(live_index):
        # Only a handful of (closed, n) groups: one batched irfft per group.
        keys = np.column_stack((fit.closed[live_index].astype(np.int64), sizes[live_index]))
        unique, inverse = np.unique(keys, axis=0, return_inverse=True)
        for group in range(len(unique)):
            members = live_index[inverse == group]
            closed = bool(unique[group, 0])
            n = int(unique[group, 1])
            m = n if closed else 2 * n
            kept = min(FOURIER_BINS, m // 2)  # Never keep the Nyquist bin (m/2) itself.
            res = np.fft.irfft(fit.bins[fit.fitted[members], :kept] * weights[:kept, None],
                               n=m, axis=1) * (m / FOURIER_FIT)
            points = n if closed else n + 1
            j = np.arange(points, dtype=np.int64)
            target = offsets[members, None] + j[None, :]
            out[target] = res[:, :points]
            query[target] = fit.starts[members, None] + (j[None, :] / n) * fit.lengths[members, None]
    degenerate = np.flatnonzero(fit.degenerate).astype(np.int64)
    if len(degenerate):
        out[offsets[degenerate]] = fit.anchor[degenerate]
        query[offsets[degenerate]] = fit.starts[degenerate]
    route_len = counts + fit.closed.astype(np.int64)
    local_start = np.repeat(np.r_[np.int64(0), np.cumsum(route_len)[:-1]], route_len)
    local = np.arange(int(route_len.sum()), dtype=np.int64) - local_start
    route = np.repeat(offsets, route_len) + local % np.repeat(counts, route_len)
    sid = np.repeat(np.arange(count, dtype=np.int64), route_len)
    if fit.closed_route and len(route) == 1:
        # One degenerate stroke: a closed route still needs two entries (plan_scene rotates it), drawn
        # as a self-edge like blank text.
        route = np.r_[route, route].astype(np.int64)
        sid = np.r_[sid, sid]
    elif fit.closed_route and route[-1] != route[0]:
        route = np.r_[route, route[:1]].astype(np.int64)
        sid = np.r_[sid, np.int64(-1)]
    steps = np.column_stack((route[:-1], route[1:])).astype(np.int64)
    is_join = sid[:-1] != sid[1:]
    joins, drawn = steps[is_join], steps[~is_join]
    empty = np.empty((0, 2), dtype=np.int64)
    edges = np.vstack((drawn, joins)) if (len(drawn) or len(joins)) else empty
    connectors = joins if len(joins) else empty
    if len(out) > MAX_TOPOLOGY_VERTICES or len(route) > MAX_TOPOLOGY_ROUTE:
        raise ValueError('Fourier exceeds the point/route detail budget.')
    return out, route, edges, connectors, query


def _fourier_bytes(value):
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, (tuple, list)):
        return sum(_fourier_bytes(item) for item in value)
    if isinstance(value, dict):
        return sum(_fourier_bytes(item) for item in value.values())
    return 0


def _fourier_freeze(value):
    if isinstance(value, np.ndarray):
        value.setflags(write=False)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _fourier_freeze(item)
    elif isinstance(value, dict):
        for item in value.values():
            _fourier_freeze(item)


def _fourier_store(cache, sizes, total, key, value):
    _fourier_freeze(value)
    size = _fourier_bytes(value)
    previous = sizes.pop(key, None)
    if previous is not None:
        total[0] -= previous
        cache.pop(key, None)
    cache[key] = value
    sizes[key] = size
    total[0] += size
    while len(cache) > FOURIER_CACHE_ENTRIES or total[0] > FOURIER_CACHE_BYTES:
        old, _ = cache.popitem(last=False)
        total[0] -= sizes.pop(old)


def fourier_cache_info():
    with _fourier_lock:
        return {'fit_hits': _fourier_stats[0], 'fit_misses': _fourier_stats[1],
                'out_hits': _fourier_stats[2], 'out_misses': _fourier_stats[3],
                'fit_entries': len(_fourier_fits), 'out_entries': len(_fourier_outputs)}


def fourier_cache_clear():
    with _fourier_lock:
        _fourier_fits.clear(); _fourier_outputs.clear()
        _fourier_fit_sizes.clear(); _fourier_output_sizes.clear()
        _fourier_fit_bytes[0] = _fourier_output_bytes[0] = 0
        _fourier_stats[:] = [0, 0, 0, 0]


def _fourier_geometry(points, route, edges, connectors, noise, step, harmonics, key=None):
    whole = bool(step.param('whole').value)
    h_s = fourier_sizing_harmonics(step.param('harmonics'))
    H = min(max(float(harmonics), 1.), float(h_s))
    fit = output = None
    if key is None:
        fit = fourier_fit(points, route, connectors, whole)
        if fit is None:
            return points, route, edges, connectors, noise
        output = fourier_rebuild(fit, fourier_sizes(fit, h_s, whole), H)
    else:
        out_key = (key, H, h_s)
        with _fourier_lock:
            entry = _fourier_outputs.get(out_key)
            if entry is not None:
                _fourier_outputs.move_to_end(out_key)
                _fourier_stats[2] += 1
                fit, output = entry
            else:
                _fourier_stats[3] += 1
        if output is None:
            with _fourier_lock:
                fit = _fourier_fits.get(key)
                if fit is not None:
                    _fourier_fits.move_to_end(key)
                    _fourier_stats[0] += 1
                else:
                    _fourier_stats[1] += 1
            if fit is None:
                fit = fourier_fit(points, route, connectors, whole)
                if fit is None:
                    return points, route, edges, connectors, noise
                with _fourier_lock:
                    _fourier_store(_fourier_fits, _fourier_fit_sizes, _fourier_fit_bytes, key, fit)
            output = fourier_rebuild(fit, fourier_sizes(fit, h_s, whole), H)
            with _fourier_lock:
                _fourier_store(_fourier_outputs, _fourier_output_sizes, _fourier_output_bytes,
                               out_key, (fit, output))
    if noise is not None:
        noise = np.interp(output[4], fit.dist, np.asarray(noise, dtype=float)[fit.route_keep])
    return output[0], output[1], output[2], output[3], noise


def _tile_copies(base_points, route, edges, connectors, noise, copy_transforms, copy_gxyz):
    """Tile base geometry across copies, connecting each copy to the next with a connector jump."""
    n_copies = len(copy_transforms)
    if n_copies <= 1:
        pts = copy_transforms[0](base_points)
        g = copy_gxyz[0]
        n = len(pts)
        return pts, route, edges, connectors, noise, (np.full(n, g[0]), np.full(n, g[1]), np.full(n, g[2]))
    n_v = len(base_points)
    n_r = len(route)
    if n_v * n_copies > MAX_TOPOLOGY_VERTICES or n_r * n_copies > MAX_TOPOLOGY_ROUTE:
        raise ValueError('Array transform exceeds the point/route detail budget.')
    base_edges = np.asarray(edges, dtype=int).reshape(-1, 2)
    base_conn = np.asarray(connectors, dtype=int).reshape(-1, 2) if len(connectors) else np.empty((0, 2), dtype=int)
    all_pts, all_routes, all_edges, all_conn = [], [], [], []
    gx_parts, gy_parts, gz_parts = [], [], []
    for k, (fn, (gx, gy, gz)) in enumerate(zip(copy_transforms, copy_gxyz)):
        off = k * n_v
        all_pts.append(fn(base_points))
        r_k = route + off
        if k > 0:
            jump = (int(all_routes[-1][-1]), int(r_k[0]))
            all_conn.append(np.array([jump], dtype=int))
            all_edges.append(np.array([jump], dtype=int))
        all_routes.append(r_k)
        if len(base_edges): all_edges.append(base_edges + off)
        if len(base_conn): all_conn.append(base_conn + off)
        gx_parts.append(np.full(n_v, float(gx)))
        gy_parts.append(np.full(n_v, float(gy)))
        gz_parts.append(np.full(n_v, float(gz)))
    if all_routes[-1][-1] != all_routes[0][0]:
        close = (int(all_routes[-1][-1]), int(all_routes[0][0]))
        all_conn.append(np.array([close], dtype=int))
        all_edges.append(np.array([close], dtype=int))
        all_routes.append(np.array([all_routes[0][0]], dtype=int))
    pts_out = np.vstack(all_pts)
    route_out = np.concatenate(all_routes)
    edges_out = np.vstack(all_edges) if all_edges else np.empty((0, 2), dtype=int)
    conn_out = np.vstack(all_conn) if all_conn else np.empty((0, 2), dtype=int)
    noise_out = np.tile(noise, n_copies) if noise is not None else None
    g_out = (np.concatenate(gx_parts), np.concatenate(gy_parts), np.concatenate(gz_parts))
    return pts_out, route_out, edges_out, conn_out, noise_out, g_out


def apply_topology_stack(points, route, edges, connectors, stack, t, s=None, tempo=120., probe=False, values=None,
                         source=None, frame_out=None, extra=None):
    """Run a transform stack that includes topology/array steps (Subdivide, Gridify, Radial array,
    Kaleidoscope, Echo, Fourier). Returns (points, route, edges, connectors, noise).

    source: a hashable structural key of the object's static geometry (None disables caching).
    extra: off-route surface points, posed and copied alongside the route; adds a sixth result."""
    pts = np.array(points, dtype=float).reshape(-1, 3)
    extra = None if extra is None else np.array(extra, dtype=float).reshape(-1, 3)
    extra_grid = None
    running = [np.zeros(3), np.eye(3)]
    route = np.asarray(route, dtype=int)
    # Edges are converted only for a step that reads them: Fourier builds its own, and a model's edge
    # list costs about 0.3 ms per pose frame to convert (F2).
    raw_edges = edges
    connectors = np.asarray(connectors, dtype=int).reshape(-1, 2) if len(connectors) else np.empty((0, 2), dtype=int)
    noise = None
    grid_indices = None
    t_float = float(t)
    names = tuple(values) if values else ()
    cur_s = s
    misses = noise_loops.misses()
    steps = active(stack)
    for i, transform in enumerate(steps):
        kind = transform.kind
        if kind not in TOPOLOGY_KINDS:
            if kind == POINTIFY: continue
            before = [a.copy() for a in running] if extra is not None else None
            pts, step_noise = apply_stack(pts, (transform,), t_float, cur_s, tempo, probe, values, grid_indices=grid_indices, frame=running, frame_out=running)
            if extra is not None:
                extra = apply_stack(extra, (transform,), t_float, None, tempo, probe, values, grid_indices=extra_grid, frame=before)[0]
            if step_noise is not None:
                noise = step_noise if noise is None else noise + step_noise
            continue
        fields = FIELDS[kind]
        ns = _expr_namespace(t_float, _PROBE_POINT, None, tempo, values) if any(p.expression for p in transform.params) else None
        vals = [_value(f, p, t_float, _PROBE_POINT, None, field_label(kind, f), tempo, values, ns, names)
                for f, p in zip(fields, transform.params)]
        vals = [float(v) if np.ndim(v) == 0 else float(v.flat[0]) for v in vals]
        if kind != FOURIER and edges is raw_edges:
            edges = np.asarray(edges, dtype=int).reshape(-1, 2)
        if kind == SUBDIVIDE:
            pts, route, edges, connectors, noise = _subdivide_geometry(pts, route, edges, connectors, noise, vals[0])
            grid_indices = None
        elif kind == GRIDIFY:
            cx, cy, cz = int(vals[0]), int(vals[1]), int(vals[2])
            sx, sy, sz = vals[3], vals[4], vals[5]
            fns, gxyz = [], []
            for iz in range(cz):
                y_range = range(cy) if iz % 2 == 0 else range(cy - 1, -1, -1)
                for iy in y_range:
                    x_range = range(cx) if (iy + iz) % 2 == 0 else range(cx - 1, -1, -1)
                    for ix in x_range:
                        off = np.array([(ix - (cx - 1) * 0.5) * sx, (iy - (cy - 1) * 0.5) * sy, (iz - (cz - 1) * 0.5) * sz])
                        fns.append(lambda p, o=off: p + o)
                        gxyz.append((ix, iy, iz))
            pts, route, edges, connectors, noise, grid_indices = _tile_copies(pts, route, edges, connectors, noise, fns, gxyz)
        elif kind == RADIAL_ARRAY:
            cnt, rad, tw, spr = int(vals[0]), vals[1], vals[2], vals[3]
            fns, gxyz = [], []
            for k in range(cnt):
                ang = np.deg2rad((k / cnt) * spr if spr >= 360. else (k / max(cnt - 1, 1)) * spr)
                rot = ang + np.deg2rad(tw * k / max(cnt - 1, 1))
                c, sn = math.cos(rot), math.sin(rot)
                ox, oy = rad * math.cos(ang), rad * math.sin(ang)
                def _mk(p, c=c, sn=sn, ox=ox, oy=oy):
                    return np.column_stack((c * p[:, 0] - sn * p[:, 1] + ox, sn * p[:, 0] + c * p[:, 1] + oy, p[:, 2]))
                fns.append(_mk); gxyz.append((k, 0, 0))
            pts, route, edges, connectors, noise, grid_indices = _tile_copies(pts, route, edges, connectors, noise, fns, gxyz)
        elif kind == KALEIDOSCOPE:
            folds, base_deg = int(vals[0]), vals[1]
            fns, gxyz = [], []
            for k in range(folds):
                ang = np.deg2rad(base_deg + k * 360.0 / folds)
                c, sn = math.cos(ang), math.sin(ang)
                flip = -1.0 if k % 2 == 1 else 1.0
                def _mk(p, c=c, sn=sn, flip=flip):
                    x = p[:, 0] * flip; y = p[:, 1]
                    return np.column_stack((c * x - sn * y, sn * x + c * y, p[:, 2]))
                fns.append(_mk); gxyz.append((k, 0, 0))
            pts, route, edges, connectors, noise, grid_indices = _tile_copies(pts, route, edges, connectors, noise, fns, gxyz)
        elif kind == ECHO:
            copies, sc, rz, ox, oy, oz = int(vals[0]), vals[1], vals[2], vals[3], vals[4], vals[5]
            fns, gxyz = [], []
            for k in range(copies):
                s_k = sc ** k
                ang = np.deg2rad(rz * k)
                c, sn = math.cos(ang), math.sin(ang)
                off = np.array([ox * k, oy * k, oz * k])
                def _mk(p, s_k=s_k, c=c, sn=sn, off=off):
                    q = p * s_k
                    return np.column_stack((c * q[:, 0] - sn * q[:, 1] + off[0], sn * q[:, 0] + c * q[:, 1] + off[1], q[:, 2] + off[2]))
                fns.append(_mk); gxyz.append((k, 0, 0))
            pts, route, edges, connectors, noise, grid_indices = _tile_copies(pts, route, edges, connectors, noise, fns, gxyz)
        elif kind == FOURIER:
            key = None
            if source is not None and noise_loops.misses() == misses:
                prefix = tuple(step for step in steps[:i] if not (step.kind == NOISE and step.noise.rate == 'Sample'))
                if not stack_varies_with_time(prefix):
                    key = (source, prefix, bool(transform.param('whole').value))
            pts, route, edges, connectors, noise = _fourier_geometry(
                pts, route, edges, connectors, noise, transform, vals[0], key)
            grid_indices = None
        if extra is not None:
            if kind in (SUBDIVIDE, FOURIER): extra_grid = None
            else:
                n_extra = len(extra)
                extra = np.vstack([fn(extra) for fn in fns])
                extra_grid = tuple(np.concatenate([np.full(n_extra, g[j], dtype=float) for g in gxyz]) for j in range(3))
        cur_s = route_positions(pts, route) if uses_position(steps[i+1:], names) else None
    if edges is raw_edges:
        edges = np.asarray(edges, dtype=int).reshape(-1, 2)
    if isinstance(frame_out, list): frame_out[:] = running
    result = (pts, route, edges, connectors, noise)
    return (*result, extra) if extra is not None else result


def noise_curve(stack):
    """First active Sample colour; further Sample steps add intensity only."""
    return next((curve_of(t.noise) for t in active(stack) if t.kind == NOISE and t.noise.rate == 'Sample'), None)


def _loop_value(table, position):
    """Catmull–Rom interpolation with periodic neighbours."""
    floor = np.floor(position).astype(np.int64); f = position-floor
    a, b, c, d = (table[(floor+offset) % len(table)].astype(float) for offset in (-1, 0, 1, 2))
    return b + .5*f*(c-a + f*(2*a-5*b+4*c-d + f*(3*(b-c)+d-a)))


def route_positions(vertices, route):
    """Each vertex's 0-1 position along a route at its first visit (unvisited: 0)."""
    vertices = np.asarray(vertices, dtype=float); route = np.asarray(route, dtype=int)
    positions = np.zeros(len(vertices))
    if len(route) < 2: return positions
    lengths = np.linalg.norm(np.diff(vertices[route], axis=0), axis=1)
    cumulative = np.concatenate(([0.], np.cumsum(lengths)))
    total = cumulative[-1] if cumulative[-1] > 1e-12 else 1.
    first, index = np.unique(route, return_index=True)  # Each vertex's first visit.
    positions[first] = cumulative[index] / total
    return positions


def migrated_pose(shape_values):
    """Version 11 rotation/spin fields -> an equivalent stack (they compose X, then Y, then Z)."""
    rotation = [float(shape_values.get(f'rotation_{axis}', 0.)) for axis in 'xyz']
    spin = [float(shape_values.get(f'spin_{axis}', 0.)) for axis in 'xyz']
    if not any(spin):
        return (Transform(ROTATE, tuple(Param(v) for v in rotation)),) if any(rotation) else ()
    if not any(rotation):
        return (Transform(SPIN, tuple(Param(v) for v in spin)),)
    # Both on: one Rotate whose spinning axes are time varying keeps the exact old pose.
    params = tuple(Param(r, f'{r:g} + {360*w:g}*t' if w else '') for r, w in zip(rotation, spin))
    return (Transform(ROTATE, params),)


# Path window: where along its route each object starts drawing, and how much it draws.
# Both are per-object numbers, static or time varying in t (evaluated per pose frame).
START_FIELD = Field('path_start', 'Start', 0., 0., 1., clip=False)  # Results wrap into 0-1.
TRACE_FIELD = Field('path_trace', 'Trace', 1., -1., 1.)  # Negative draws backwards from Start.
PATH_HELP = {
    'path_start': 'Where the object starts drawing: 0–1 along its route (0 = its first point). Right-click for Time varying….',
    'path_trace': 'How much of the route is drawn from Start: 1 = all of it, 0.25 = a quarter, negative = backwards, '
                  '0 = hidden. The object keeps its share of each cycle. Right-click for Time varying….',
}
PATH_EXPRESSION_HELP = ("Time varying: an expression of t (seconds), p (beats) and the object's Variables (Transform tab), "
                        'evaluated once per pose frame. '
                        'Press Enter to apply; right-click › Static to go back.')


def validate_path(start, trace, variables=()):
    """variables: the object's transform_variables, which Start and Trace may read (T5)."""
    names = variable_names(variables)
    for field, param in ((START_FIELD, start), (TRACE_FIELD, trace)):
        if not isinstance(param, Param) or isinstance(param.value, bool) or not isinstance(param.value, (int, float)) or not math.isfinite(param.value):
            raise ValueError(f'Path {field.label} must be a finite number.')
        if not field.low <= param.value <= field.high:
            raise ValueError(f'Path {field.label} must be between {field.low:g} and {field.high:g}.')
        if not isinstance(param.expression, str): raise ValueError(f'Path {field.label}: invalid expression.')
        validate_points(param.points, f'Path {field.label}')
        if param.expression: path_expression(param.expression, f'Path {field.label}', names)
    path_window(start, trace, 0., values=variable_values(variables, 0.))


@lru_cache(maxsize=256)
def path_expression(text, label='expression', names=()):
    """Whole-object numbers have no point coordinates: only t (and s, always 0 here), and the
    object's variables (names, T5)."""
    return parse_expression(text, tuple(names), label)


def path_window(start, trace, t, tempo=120., values=None):
    """(start 0-1, trace -1..1) at pose time t; values: the object's variables at t."""
    t_float = float(t)
    ns = _expr_namespace(t_float, _PROBE_POINT, None, tempo, values) if (start.expression or trace.expression) else None
    names = tuple(values) if values else ()
    s_val = _value(START_FIELD, start, t_float, _PROBE_POINT, None, f'Path {START_FIELD.label}', tempo, values, ns, names)
    t_val = _value(TRACE_FIELD, trace, t_float, _PROBE_POINT, None, f'Path {TRACE_FIELD.label}', tempo, values, ns, names)
    w0 = float(s_val) if np.ndim(s_val) == 0 else float(s_val.flat[0])
    w1 = float(t_val) if np.ndim(t_val) == 0 else float(t_val.flat[0])
    return w0 % 1. if w0 != 1. else 1., w1


def trim_route(vertices, route, connectors, start, trace):
    """Cut a closed route to the piece from start, trace of its length long (both by arc length).

    Returns (vertices with the two cut points appended, closed route piece→back to its first
    point, drawn edges, connector edges incl. the closing step, (i, j, f) for the appended
    points so per-vertex data can be interpolated), or None when the route has no length.
    """
    vertices = np.asarray(vertices, dtype=float); route = np.asarray(route, dtype=int)
    closed = route if route[0] == route[-1] else np.r_[route, route[0]]
    lengths = np.linalg.norm(np.diff(vertices[closed], axis=0), axis=1)
    total = float(lengths.sum())
    if total < 1e-12 or len(closed) < 2: return None
    body = closed[:-1]
    extended = np.r_[np.tile(body, 3), body[0]]
    cumulative = np.concatenate(([0.], np.cumsum(np.tile(lengths, 3))))
    jumps = connector_steps(extended, connectors)
    u0 = (start + 1.) * total; u1 = u0 + trace * total
    lo, hi = min(u0, u1), max(u0, u1)

    def cut(u):
        k = int(np.clip(np.searchsorted(cumulative, u, side='right') - 1, 0, len(extended) - 2))
        span = cumulative[k+1] - cumulative[k]
        return k, (u - cumulative[k]) / span if span > 0 else 0.

    (ka, fa), (kb, fb) = cut(lo), cut(hi)
    n = len(vertices)
    a = vertices[extended[ka]] + fa * (vertices[extended[ka+1]] - vertices[extended[ka]])
    b = vertices[extended[kb]] + fb * (vertices[extended[kb+1]] - vertices[extended[kb]])
    inner_idx = np.arange(ka + 1, kb + 1, dtype=np.int64)
    if len(inner_idx):
        inner_idx = inner_idx[(cumulative[inner_idx] > lo) & (cumulative[inner_idx] < hi)]
    path_arr = np.empty(len(inner_idx) + 2, dtype=np.int64)
    path_arr[0] = n
    path_arr[1:-1] = extended[inner_idx]
    path_arr[-1] = n + 1
    steps_arr = np.empty(len(inner_idx) + 1, dtype=np.int64)
    steps_arr[0] = ka
    steps_arr[1:] = inner_idx
    if trace < 0:
        path_arr = path_arr[::-1]
        steps_arr = steps_arr[::-1]
    piece = np.empty(len(path_arr) + 1, dtype=np.int64)
    piece[:-1] = path_arr
    piece[-1] = path_arr[0]
    segs = np.column_stack((path_arr[:-1], path_arr[1:]))
    is_jump = jumps[steps_arr]
    drawn_segs = segs[~is_jump]
    join_segs = segs[is_jump]
    closing = np.array([[path_arr[-1], path_arr[0]]], dtype=int)
    joins_arr = np.vstack((closing, join_segs)) if len(join_segs) else closing
    edges = np.vstack((drawn_segs, joins_arr)) if len(drawn_segs) else joins_arr
    weights = ((int(extended[ka]), int(extended[ka+1]), fa), (int(extended[kb]), int(extended[kb+1]), fb))
    return np.vstack((vertices, a, b)), piece, edges, joins_arr, weights


def connector_steps(route, connectors):
    connectors = np.asarray(connectors, dtype=np.int64).reshape(-1, 2)
    if not len(connectors): return np.zeros(len(route) - 1, dtype=bool)
    route = np.asarray(route, dtype=np.int64)
    c_lo = np.minimum(connectors[:, 0], connectors[:, 1])
    c_hi = np.maximum(connectors[:, 0], connectors[:, 1])
    c_keys = np.sort((c_lo << 32) | c_hi)
    r0, r1 = route[:-1], route[1:]
    r_keys = (np.minimum(r0, r1) << 32) | np.maximum(r0, r1)
    idx = np.searchsorted(c_keys, r_keys)
    return (idx < len(c_keys)) & (c_keys[np.minimum(idx, len(c_keys) - 1)] == r_keys)


# Object variables (T5, 0.81.0) -------------------------------------------------------------
# Shape.transform_variables: up to MAX_OBJECT_VARIABLES function_plot.Variables that belong to
# the object (not to its equation), shared by every step and by Path Start and Trace. Each is
# evaluated once per pose frame, before the stack: its expression of t and p (s reads 0, as in
# Path Start), or its slider value, times its automation gain; NaN gives min, and the result is
# clipped to min..max (as equation variables are). A variable's expression never reads other
# variables. Automation is the Variable's own points, addressed by lane_access as
# ('transform_variable', i, name): never a Shape.lanes entry, so R1's parked variable lanes
# ('variable:<name>') and an equation variable's ('variable', i, name) never meet it.
MAX_OBJECT_VARIABLES = MAX_VARIABLES
# x, y, z: point coordinates; gx, gy, gz: Gridify's copy index (T2). t, p, s, functions and
# constants are refused by function_plot.validate_variable_name.
TRANSFORM_RESERVED = ('x', 'y', 'z', 'gx', 'gy', 'gz')
NEW_VARIABLE_NAMES = (*'abcdfghjkmnqruvw', *(f'v{i}' for i in range(1, 40)))  # + Variable takes the first free one.
VARIABLE_EXPRESSION_HELP = ('Time varying: an expression of t (seconds) and p (beats), evaluated once per pose frame '
                            'and clipped to min–max (s reads 0). Press Enter to apply; right-click › Static for the slider.')


def variable_names(variables):
    return tuple(variable.name for variable in variables)


def check_variable_name(name, others=(), taken=None):
    """Refuse a name an object variable cannot have (ValueError says why). others: the object's
    other variable names; taken: {name: what uses it} for the object's equation variables."""
    validate_variable_name(name)
    if name in TRANSFORM_RESERVED:
        what = 'a point coordinate' if len(name) == 1 else "Gridify's copy index"
        raise ValueError(f'{name} is reserved in transforms ({what}); choose another name.')
    if name in others: raise ValueError(f'This object already has a variable {name}; choose another name.')
    if taken and name in taken:
        raise ValueError(f"{name} is a variable of this object's {taken[name]}; choose another name.")


def validate_object_variables(variables, taken=None):
    """Shape.transform_variables. taken: {name: what uses it} (the object's equation variables,
    active or parked), refused as names (user decision, November 21, 2026)."""
    if not isinstance(variables, tuple) or len(variables) > MAX_OBJECT_VARIABLES:
        raise ValueError(f'Use at most {MAX_OBJECT_VARIABLES} variables per object.')
    names = []
    for variable in variables:
        if not isinstance(variable, Variable): raise ValueError('Invalid object variable.')
        check_variable_name(variable.name, names, taken)
        validate_variable(variable)
        names.append(variable.name)


def new_variable_name(used):
    return next(name for name in NEW_VARIABLE_NAMES if name not in used)


def variable_values(variables, t, tempo=120.):
    """{name: value} of an object's variables at pose time t, in their order (one float each)."""
    if not variables: return {}
    t = float(t)
    namespace = None
    values = {}
    with np.errstate(all='ignore'):
        for variable in variables:
            if variable.expression:
                if namespace is None:
                    namespace = dict(_BASE_NAMESPACE)
                    namespace['t'] = np.full(1, t)
                    namespace['p'] = np.full(1, tempo.beats(t) if hasattr(tempo, 'beats') else t * tempo / 60.)
                    namespace['s'] = np.zeros(1)
                label = f'Variable {variable.name}'
                try: value = eval(parse_expression(variable.expression, (), label), namespace)
                except (ArithmeticError, ValueError, TypeError) as error: raise ValueError(f'{label}: {error}') from None
                value = np.asarray(value, dtype=float)
                if value.size != 1: raise ValueError(f'{label}: expression must give one value.')
                value = float(value.reshape(-1)[0])
            else: value = float(variable.value)
            if variable.points: value *= float(gain_at(variable.points, variable.clock, t))
            values[variable.name] = variable.low if math.isnan(value) else min(max(value, variable.low), variable.high)
    return values


def read_object_variable(item):
    """A Variable from its scene document (Variable.document)."""
    if not isinstance(item, dict) or not {'name', 'value', 'low', 'high'} <= set(item) <= {'name', 'value', 'low', 'high', 'expression', 'points'}:
        raise ValueError('Object variable fields are missing or unsupported.')
    item = dict(item)
    if 'points' in item: item['points'] = read_points(item['points'], f'Variable {item["name"]}')
    return Variable(**item)


def renamed_expression(text, old, new):
    """text with each reference to the name old (an AST Name) spelled new; everything else is
    kept as typed. Text that does not parse is returned unchanged."""
    # Python reads names in NFKC form, so a full-width ｋ is the name k.
    if not text or old not in unicodedata.normalize('NFKC', text): return text
    body = text.strip()
    try: tree = ast.parse(body, mode='eval')
    except SyntaxError: return text
    nodes = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == old]
    if not nodes: return text
    if any(node.lineno != 1 or node.end_lineno != 1 for node in nodes):
        for node in nodes: node.id = new
        result = ast.unparse(tree)
    else:
        encoded = body.encode('utf-8')  # Column offsets count UTF-8 bytes.
        for node in sorted(nodes, key=lambda node: node.col_offset, reverse=True):
            encoded = encoded[:node.col_offset] + new.encode('utf-8') + encoded[node.end_col_offset:]
        result = text[:len(text) - len(text.lstrip())] + encoded.decode('utf-8') + text[len(text.rstrip()):]
    if len(result) > MAX_EXPRESSION_LENGTH:
        raise ValueError(f'Renaming {old} to {new} makes an expression longer than {MAX_EXPRESSION_LENGTH} characters.')
    return result


def _renamed_param(param, old, new):
    if not param.expression: return param
    text = renamed_expression(param.expression, old, new)
    return param if text == param.expression else replace(param, expression=text)


def renamed_variable(shape, old, new):
    """shape with its object variable old renamed new, and every step, Start and Trace
    expression that reads it following the rename (by AST names, as migrate_tempo_variable)."""
    steps = []
    for step in shape.transforms:
        params = tuple(_renamed_param(param, old, new) for param in step.params)
        steps.append(step if params == step.params else replace(step, params=params))
    extra = {}
    matrix = getattr(shape, 'matrix', None)
    if matrix is not None:  # Matrix Swap/Fall speed expressions read object variables too.
        renamed = replace(matrix, text_speed=_renamed_param(matrix.text_speed, old, new),
                          fall_speed=_renamed_param(matrix.fall_speed, old, new))
        if renamed != matrix: extra['matrix'] = renamed
    return replace(shape, transform_variables=tuple(replace(v, name=new) if v.name == old else v for v in shape.transform_variables),
                   transforms=tuple(steps), path_start=_renamed_param(shape.path_start, old, new),
                   path_trace=_renamed_param(shape.path_trace, old, new), **extra)


def variables_in_use(shape):
    """Names of the object's variables that a step, Start, Trace or Matrix speed expression reads."""
    names = variable_names(shape.transform_variables)
    if not names: return set()
    used = set()
    params = [param for step in shape.transforms for param in step.params]
    matrix = getattr(shape, 'matrix', None)
    if matrix is not None: params += [matrix.text_speed, matrix.fall_speed]
    for param in (*params, shape.path_start, shape.path_trace):
        if param.expression:
            try: used |= set(compiled_expression(param.expression, 'expression', names).co_names) & set(names)
            except ValueError: continue
    return used
