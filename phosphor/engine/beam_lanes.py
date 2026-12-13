"""Absolute beam automation and perceptual colour, independent of the renderer and Qt."""
from dataclasses import dataclass, replace
from bisect import bisect_right
from functools import lru_cache
import math
import re
from types import MappingProxyType
from collections.abc import Mapping

import numpy as np

from phosphor.engine import automation, function_plot
from phosphor.engine.transforms import Param
from phosphor.engine.identity_cache import Identity

BEAM_LANES = ('intensity', 'decay_time', 'flash_color', 'decay_color')
SCALAR_LANES = ('intensity', 'decay_time')
COLOR_LANES = ('flash_color', 'decay_color')
PREFERENCE_KEYS = dict(intensity='beam_intensity', decay_time='afterglow_time',
                       flash_color='flash_color', decay_color='afterglow_color')
# The Appearance ranges (glow_trail.VISUAL_RANGES['beam_intensity'], phosphor.PROFILE_RANGES['afterglow_time']),
# copied so the engine never imports the display package; test_beam_lanes keeps them equal.
SCALAR_RANGES = dict(intensity=(.1, 64.), decay_time=(.001, 5.))
COLOUR_ROWS = BEAM_LANES
COLOUR_FIELDS = {name: (('value',) if name in SCALAR_LANES else ('hue', 'chroma', 'lightness'))
                 for name in COLOUR_ROWS}
COLOUR_RANGES = dict(hue=(0., 360.), chroma=(0., .4), lightness=(0., 1.))
_HEX = re.compile(r'#[0-9a-fA-F]{6}\Z')


@dataclass(frozen=True)
class SceneColourRow:
    name: str
    on: bool = False
    params: tuple = ()


def validate_colour(rows, label='Scene colour'):
    if not isinstance(rows, tuple): raise ValueError(f'{label}: rows must be a tuple.')
    previous = -1
    for row in rows:
        if not isinstance(row, SceneColourRow) or row.name not in COLOUR_ROWS:
            raise ValueError(f'{label}: unknown colour row.')
        index = COLOUR_ROWS.index(row.name)
        if index <= previous: raise ValueError(f'{label}: rows must be unique and in colour order.')
        previous = index
        if type(row.on) is not bool: raise ValueError(f'{label}: on must be boolean.')
        if not isinstance(row.params, tuple) or len(row.params) != len(COLOUR_FIELDS[row.name]):
            raise ValueError(f'{label}: wrong field count.')
        for field, param in zip(COLOUR_FIELDS[row.name], row.params):
            low, high = SCALAR_RANGES[row.name] if field == 'value' else COLOUR_RANGES[field]
            if not isinstance(param, Param) or not _finite(param.value) or not low <= param.value <= high:
                raise ValueError(f'{label}: {field} outside its range.')
            if not isinstance(param.expression, str): raise ValueError(f'{label}: expression must be text.')
            if param.expression: function_plot.beam_function(param.expression, (), label)
            automation.validate_points(param.points, label)


def colour_document(rows):
    return {row.name: dict(on=row.on, **{field: param.document()
            for field, param in zip(COLOUR_FIELDS[row.name], row.params)}) for row in rows}


def read_colour(value, label='Scene colour'):
    if not isinstance(value, dict) or set(value) - set(COLOUR_ROWS):
        raise ValueError(f'{label}: unknown colour rows.')
    rows = []
    for name in COLOUR_ROWS:
        if name not in value: continue
        item = value[name]
        if not isinstance(item, dict) or set(item) != {'on', *COLOUR_FIELDS[name]}:
            raise ValueError(f'{label}: invalid row fields.')
        rows.append(SceneColourRow(name, item['on'], tuple(Param.read(item[f], label) for f in COLOUR_FIELDS[name])))
    rows = tuple(rows)
    validate_colour(rows, label)
    return rows


def oklch_to_colour_units(lch):
    """OKLCh (L, C, h) to the scene's displayed (Hue, Chroma, Lightness)."""
    return np.asarray(lch, dtype=float)[..., [2, 1, 0]]


def colour_units_to_oklch(values):
    """Scene display units to OKLCh; keep unit policy paired with the inverse above."""
    return np.asarray(values, dtype=float)[..., [2, 1, 0]]


def colour_value(row, seconds, beats, preferences):
    """Evaluate scene Params; unbaked Sandbox lanes hold their first gain."""
    seconds, beats = np.broadcast_arrays(np.asarray(seconds, float), np.asarray(beats, float))
    fallback = _preference(preferences, PREFERENCE_KEYS[row.name])
    defaults = ((fallback,) if row.name in SCALAR_LANES else
                oklch_to_colour_units(oklab_to_oklch(srgb_to_oklab(hex_to_srgb(fallback)))))
    result = []
    for field, param, default in zip(COLOUR_FIELDS[row.name], row.params, defaults):
        value = (function_plot.evaluate_beam(function_plot.beam_function(param.expression, ()), t=seconds, p=beats)
                 if param.expression else np.asarray(param.value))
        with np.errstate(all='ignore'):
            value = value * automation.gain_at(param.points, param.clock, seconds)
        value = np.broadcast_to(_safe(value, param.value, default), seconds.shape)
        low, high = SCALAR_RANGES[row.name] if field == 'value' else COLOUR_RANGES[field]
        result.append(value % 360. if field == 'hue' else np.clip(value, low, high))
    if row.name in SCALAR_LANES:
        return float(result[0]) if seconds.ndim == 0 else result[0]
    return _hex(oklch_to_srgb(colour_units_to_oklch(np.stack(result, axis=-1))))


def to_roll(name, value):
    """Absolute scalar units to the roll's logarithmic −1…1 domain (handles too)."""
    low, high = SCALAR_RANGES[name]
    return 2 * math.log(min(high, max(low, value)) / low) / math.log(high / low) - 1


def from_roll(name, g):
    low, high = SCALAR_RANGES[name]
    return min(high, max(low, low * (high / low) ** ((min(1., max(-1., g)) + 1) / 2)))


@dataclass(frozen=True)
class BeamLane:
    points: tuple = ()
    function: object = None

    def __post_init__(self):
        if isinstance(self.function, Mapping):
            object.__setattr__(self, 'function', MappingProxyType(dict(self.function)))

    def __hash__(self):
        function = tuple(sorted(self.function.items())) if isinstance(self.function, Mapping) else self.function
        return hash((self.points, function))


def active(lane):
    f = lane.function
    present = lambda value: value.strip() if isinstance(value, str) else value
    return bool(lane.points or (any(present(v) for v in f.values()) if isinstance(f, Mapping) else present(f)))


def _finite(value):
    try: return type(value) in (int, float) and math.isfinite(value)
    except OverflowError: return False


def validate_beam(beam, label='Beam'):
    if not isinstance(beam, tuple): raise ValueError(f'{label}: beam must be a tuple.')
    previous = ''
    for entry in beam:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError(f'{label}: expected name and BeamLane.')
        name, lane = entry
        if name not in BEAM_LANES or name <= previous:
            raise ValueError(f'{label}: lane names must be allowed, unique and sorted.')
        previous = name
        if not isinstance(lane, BeamLane) or not active(lane):
            raise ValueError(f'{label}: stored lanes must be active BeamLanes.')
        if not isinstance(lane.points, tuple) or len(lane.points) > automation.MAX_POINTS:
            raise ValueError(f'{label}: too many points or points are not a tuple.')
        last, same = -1., 0
        for point in lane.points:
            if not isinstance(point, tuple) or len(point) not in (3, 5):
                raise ValueError(f'{label}: invalid beam point.')
            beat, value, shape = point[:3]
            if shape not in automation.SHAPES or len(point) != (5 if shape == 'curve' else 3):
                raise ValueError(f'{label}: curves need two handles.')
            same = same + 1 if beat == last else 1
            if not _finite(beat) or not 0 <= beat <= automation.MAX_BEATS or beat < last or same > 2:
                raise ValueError(f'{label}: invalid beat order; at most two nodes per beat.')
            last = beat
            low, high = SCALAR_RANGES[name] if name in SCALAR_LANES else (0., 1.)
            if name in SCALAR_LANES:
                if not _finite(value) or not low <= value <= high:
                    raise ValueError(f'{label}: scalar value outside its range.')
            elif not isinstance(value, str) or not _HEX.fullmatch(value):
                raise ValueError(f'{label}: colours must be #rrggbb.')
            if any(not _finite(h) or not low <= h <= high for h in point[3:]):
                raise ValueError(f'{label}: handles outside their range.')
        f = lane.function
        if f is None: continue
        if name in SCALAR_LANES:
            if not isinstance(f, str): raise ValueError(f'{label}: scalar functions must be text.')
            if f: function_plot.beam_function(f, ('v',), label)
        else:
            if not isinstance(f, Mapping) or set(f) - {'L', 'C', 'h'}:
                raise ValueError(f'{label}: colour functions need L, C and h fields.')
            for text in f.values():
                if not isinstance(text, str): raise ValueError(f'{label}: expressions must be text.')
                if text: function_plot.beam_function(text, ('l', 'c', 'h'), label)


def set_lane(beam, name, lane):
    if name not in BEAM_LANES: raise ValueError('Invalid beam lane name.')
    values = [(n, v) for n, v in beam if n != name]
    if lane is not None and active(lane): values.append((name, lane))
    result = tuple(sorted(values))
    validate_beam(result)
    return result


def with_function(beam, name, function):
    lane = dict(beam).get(name, BeamLane())
    return set_lane(beam, name, replace(lane, function=function))


def one_node(value, beat=0.):
    return BeamLane(((beat, value, 'linear'),))


def srgb_to_linear(rgb):
    rgb = np.asarray(rgb, dtype=float)
    return np.where(rgb <= .04045, rgb / 12.92, ((np.maximum(rgb, 0.) + .055) / 1.055)**2.4)


def linear_to_srgb(rgb):
    rgb = np.clip(np.asarray(rgb, dtype=float), 0., 1.)
    return np.where(rgb <= .0031308, 12.92*rgb, 1.055*rgb**(1/2.4) - .055)


def srgb_to_oklab(rgb):
    # Bjorn Ottosson's linear sRGB -> LMS -> OKLab matrices.
    lms = srgb_to_linear(rgb) @ np.array([[.4122214708, .5363325363, .0514459929],
        [.2119034982, .6806995451, .1073969566], [.0883024619, .2817188376, .6299787005]]).T
    return np.cbrt(lms) @ np.array([[.2104542553, .7936177850, -.0040720468],
        [1.9779984951, -2.4285922050, .4505937099], [.0259040371, .7827717662, -.8086757660]]).T


def oklab_to_srgb(lab):
    lms = np.asarray(lab, dtype=float) @ np.array([[1., .3963377774, .2158037573],
        [1., -.1055613458, -.0638541728], [1., -.0894841775, -1.2914855480]]).T
    rgb = lms**3 @ np.array([[4.0767416621, -3.3077115913, .2309699292],
        [-1.2684380046, 2.6097574011, -.3413193965], [-.0041960863, -.7034186147, 1.7076147010]]).T
    return np.clip(linear_to_srgb(rgb), 0., 1.)


def oklab_to_oklch(lab):
    lab = np.asarray(lab, dtype=float)
    return np.stack((lab[..., 0], np.hypot(lab[..., 1], lab[..., 2]),
                     np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.), axis=-1)


def oklch_to_oklab(lch):
    lch = np.asarray(lch, dtype=float)
    hue = np.radians(lch[..., 2] % 360.)
    return np.stack((lch[..., 0], lch[..., 1]*np.cos(hue), lch[..., 1]*np.sin(hue)), axis=-1)


def oklch_to_srgb(lch):
    return oklab_to_srgb(oklch_to_oklab(lch))


def hex_to_srgb(color):
    return np.array([int(color[i:i+2], 16)/255. for i in (1, 3, 5)])


def _hex(rgb):
    rgb = np.asarray(rgb)
    def encode(v): return '#' + ''.join(f'{int(x):02x}' for x in np.rint(np.clip(v, 0., 1.)*255))
    if rgb.ndim == 1: return encode(rgb)
    return np.array([encode(v) for v in rgb.reshape(-1, 3)]).reshape(rgb.shape[:-1])


def blend(a_hex, b_hex, u):
    u = np.clip(np.asarray(u, dtype=float), 0., 1.)
    a, b = srgb_to_oklab(hex_to_srgb(a_hex)), srgb_to_oklab(hex_to_srgb(b_hex))
    return _hex(oklab_to_srgb(a + u[..., None]*(b-a)))


def _indices(points, beats):
    nodes = np.array([p[0] for p in points])
    i = np.clip(np.searchsorted(nodes, beats, side='right') - 1, 0, len(points)-1)
    j = np.minimum(i+1, len(points)-1)
    span = nodes[j] - nodes[i]
    u = np.clip((beats-nodes[i])/np.where(span > 0, span, 1.), 0., 1.)
    return i, j, np.where(span > 0, u, 0.)


def _safe(value, node, fallback):
    return np.where(np.isfinite(value), value, np.where(np.isfinite(node), node, fallback))


def scalar_value(lane, beats, seconds, fallback, name='intensity'):
    """Evaluate in absolute units; name selects the scalar lane's output range."""
    beats, seconds = np.broadcast_arrays(np.asarray(beats, float), np.asarray(seconds, float))
    low, high = SCALAR_RANGES[name]
    fallback = np.clip(fallback if np.isfinite(fallback) else low, low, high)
    node = automation.gain_at(lane.points, (1., 0.), beats) if lane.points else np.full(beats.shape, fallback)
    value = node
    if lane.function:
        code = function_plot.beam_function(lane.function, ('v',))
        value = function_plot.evaluate_beam(code, t=seconds, p=beats, v=node)
    value = np.clip(_safe(value, node, fallback), low, high)
    return float(value) if beats.ndim == 0 else value


def color_value(lane, beats, seconds, fallback_hex):
    """Return a #rrggbb string, or an array of strings with the broadcast clock shape."""
    beats, seconds = np.broadcast_arrays(np.asarray(beats, float), np.asarray(seconds, float))
    fallback = srgb_to_oklab(hex_to_srgb(fallback_hex))
    node = np.broadcast_to(fallback, (*beats.shape, 3))
    if lane.points:
        points = lane.points
        i, j, u = _indices(points, beats)
        labs = srgb_to_oklab(np.array([hex_to_srgb(p[1]) for p in points]))
        shapes = np.array([p[2] for p in points])[i]
        h1 = np.array([p[3] if len(p) == 5 else 1/3 for p in points])[i]
        h2 = np.array([p[4] if len(p) == 5 else 2/3 for p in points])[i]
        u = np.where(shapes == 'hold', 0., np.where(shapes == 'curve',
                     3*(1-u)**2*u*h1 + 3*(1-u)*u*u*h2 + u**3, u))
        node = labs[i] + u[..., None]*(labs[j]-labs[i])
    lch = oklab_to_oklch(node)
    base = oklab_to_oklch(fallback)
    values = dict(t=seconds, p=beats, l=lch[..., 0], c=lch[..., 1], h=lch[..., 2])
    result = []
    for k, component in enumerate(('L', 'C', 'h')):
        text = lane.function.get(component, '') if lane.function else ''
        value = function_plot.evaluate_beam(function_plot.beam_function(text, ('l', 'c', 'h')), **values) if text else lch[..., k]
        value = np.broadcast_to(_safe(value, lch[..., k], base[k]), beats.shape)
        result.append(value % 360. if k == 2 else np.clip(value, 0., 1. if k == 0 else .4))
    return _hex(oklch_to_srgb(np.stack(result, axis=-1)))


def _preference(preferences, key):
    if key in preferences: return preferences[key]
    return preferences['phosphor_custom'][key]


def _resolve(beam, beats, seconds, preferences, source):
    result = {}
    for name, lane in beam:
        if not active(lane): continue
        key = PREFERENCE_KEYS[name]
        fallback = _preference(preferences, key)
        value = scalar_value(lane, beats, seconds, fallback, name) if name in SCALAR_LANES else color_value(lane, beats, seconds, fallback)
        result[key] = (value, source)
    return result


def resolve_scene(settings, seconds, preferences):
    tempo = settings.tempo
    beats = tempo.beats(seconds) if hasattr(tempo, 'beats') else np.asarray(seconds)*tempo/60.
    return {PREFERENCE_KEYS[row.name]: (colour_value(row, seconds, beats, preferences), 'scene')
            for row in settings.colour if row.on}


@lru_cache(maxsize=32)
def _scene_tracks(key):
    tracks = {}
    for clip in key.value.clips:
        # Composer currently has a single scene track; reserve its number as zero.
        tracks.setdefault(getattr(clip, 'track', 0), []).append(clip)
    return tuple((tuple(c.start for c in clips), tuple(clips))
                 for _, clips in sorted(tracks.items()))


@lru_cache(maxsize=32)
def _has_project_beam(key):
    project = key.value
    return bool(project.beam or any(row.on for clip in project.clips for row in clip.settings.colour))


def has_project_beam(project):
    """Cache the lane-presence scan on the immutable edited project's identity."""
    return _has_project_beam(Identity(project))


def resolve(project, song_beats, preferences):
    """Preference keys mapped to (value, source); missing keys use machine preferences."""
    seconds = float(project.seconds(song_beats))
    result = _resolve(project.beam, song_beats, seconds, preferences, 'project')
    for starts, clips in _scene_tracks(Identity(project)):
        index = bisect_right(starts, song_beats)-1
        if index < 0: continue
        clip = clips[index]
        if clip.muted or song_beats >= clip.end: continue
        if not any(row.on and PREFERENCE_KEYS[row.name] not in result for row in clip.settings.colour): continue
        # Same scene origin as composition.render_song/clip_settings; nodes stay clip-local.
        origin = clip.start - clip.time_offset if clip.local_time else 0.
        scene_seconds = seconds - float(project.seconds(origin))
        # Reuse composition's baked Param clock: lane nodes are clip-local beats,
        # while expressions read scene seconds and scene beats (including time_offset).
        from phosphor.engine.composition import clip_lane_clock, bake_colour
        clock, tempo = clip_lane_clock(clip, project)
        scene_beats = tempo.beats(scene_seconds) if hasattr(tempo, 'beats') else scene_seconds*tempo/60.
        for row in bake_colour(clip.settings.colour, clock):
            key = PREFERENCE_KEYS[row.name]
            if row.on and key not in result:
                result[key] = (colour_value(row, scene_seconds, scene_beats, preferences), 'scene')
    return result


def beam_document(beam):
    return {name: dict(points=automation.points_document(lane.points),
                      **({'function': dict(lane.function) if isinstance(lane.function, Mapping) else lane.function}
                         if lane.function is not None else {})) for name, lane in beam}


def read_beam(value, label='Beam'):
    if not isinstance(value, dict): raise ValueError(f'{label}: expected an object.')
    lanes = []
    for name, item in value.items():
        if not isinstance(item, dict) or set(item) - {'points', 'function'}:
            raise ValueError(f'{label}: invalid lane fields.')
        points = item.get('points', [])
        if not isinstance(points, list) or any(not isinstance(p, list) for p in points):
            raise ValueError(f'{label}: expected a list of points.')
        lanes.append((name, BeamLane(tuple(tuple(p) for p in points), item.get('function'))))
    beam = tuple(sorted(lanes))
    validate_beam(beam, label)
    return beam
