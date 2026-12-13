"""Video trace data (VT1): the recipe plus the content-addressed bake store.

A scene keeps only the recipe, the bake key and the trace's first frame. The full bake is a
Model whose ModelAnimation holds every frame, saved in a `<key>.phtrace` sidecar beside the
document or in the per-user store. Nothing here is Qt-aware.
"""
from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading

import numpy as np

from phosphor.engine.model_animation import ModelAnimation
from phosphor.engine.model_object import Model
from phosphor.engine.trace_geometry import TraceSettings

VIDEO_TRACE_OBJECT = 'Video trace'
BAKE_FORMAT = 'phosphor-trace-bake'
BAKE_VERSION = 1
BAKE_SUFFIX = '.phtrace'
MAX_TRACE_SECONDS = 60.
MAX_TRACE_RATE = 30.

_HEX_KEY = re.compile(r'[0-9a-f]{64}\Z')
_MAX_CACHE = 16
_bakes = OrderedDict()
_bakes_lock = threading.Lock()  # Bakes are made on a worker thread while the GUI reads the cache.


def _is_hex(value):
    return isinstance(value, str) and _HEX_KEY.fullmatch(value) is not None


def _is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def bake_key(model):
    """Content key of a bake: its whole documented model, animation included."""
    if model.animation is None:
        raise ValueError('A video trace bake needs an animation.')
    text = json.dumps(model.document(), sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class VideoTrace:
    path: str                 # Source video path, '' when the video is gone.
    name: str                 # File name shown to the user.
    size: int                 # Source file size in bytes, 0 when unknown.
    fingerprint: str          # Source content fingerprint, '' when unknown.
    start: float              # In point in seconds.
    end: float                # Out point in seconds.
    fps: float                # Bake frame rate.
    settings: TraceSettings
    key: str                  # Bake key, 64 lowercase hex digits.
    model: Model              # Still frame (vertices and edges); animation is the bake.

    @property
    def missing_bake(self):
        return self.model.animation is None

    def validate(self):
        if self.__dict__.get('_valid'):
            return
        if not isinstance(self.path, str):
            raise ValueError('The video trace source path must be text.')
        if not isinstance(self.name, str) or not 1 <= len(self.name) <= 255:
            raise ValueError('A video trace needs a file name of 1-255 characters.')
        if type(self.size) is not int or self.size < 0:
            raise ValueError('The video trace file size must be zero or more bytes.')
        if not (self.fingerprint == '' or _is_hex(self.fingerprint)):
            raise ValueError('The video trace fingerprint must be 64 lowercase hex digits or empty.')
        if not _is_hex(self.key):
            raise ValueError('The video trace bake key must be 64 lowercase hex digits.')
        if not _is_number(self.start) or self.start < 0:
            raise ValueError('The video trace in point must be zero or more seconds.')
        if not _is_number(self.end) or not 0 < self.end - self.start <= MAX_TRACE_SECONDS + 1e-9:
            raise ValueError(f'The video trace must last 0-{MAX_TRACE_SECONDS:g} seconds.')
        if not _is_number(self.fps) or not 0 < self.fps <= MAX_TRACE_RATE:
            raise ValueError(f'The video trace frame rate must be 0-{MAX_TRACE_RATE:g} fps.')
        if not isinstance(self.settings, TraceSettings):
            raise ValueError('Invalid trace settings.')
        self.settings.validate()
        if not isinstance(self.model, Model):
            raise ValueError('Invalid video trace model.')
        animation = self.model.animation
        if animation is not None and not isinstance(animation, ModelAnimation):
            raise ValueError('The video trace bake is not a model animation.')
        self.model.validate()
        if len(self.model.vertices) != self.settings.points:
            raise ValueError('The video trace still frame does not match the trace detail.')
        if np.any(np.asarray(self.model.vertices, dtype=float)[:, 2] != 0):
            raise ValueError('Video trace vertices must lie in the z = 0 plane.')
        if animation is not None:
            if animation.fps != self.fps:
                raise ValueError('The video trace bake frame rate does not match the trace.')
            if bake_key(self.model) != self.key:
                raise ValueError('The video trace bake key does not match the trace.')
        object.__setattr__(self, '_valid', True)

    def document(self):
        """The recipe and still frame only: the bake never goes into a scene file."""
        return dict(source=dict(path=self.path, name=self.name, size=self.size,
                                fingerprint=self.fingerprint),
                    start=self.start, end=self.end, fps=self.fps,
                    settings=self.settings.document(), key=self.key,
                    still=dict(vertices=[list(v) for v in self.model.vertices],
                               edges=[list(e) for e in self.model.edges]))

    @classmethod
    def read(cls, value):
        keys = {'source', 'start', 'end', 'fps', 'settings', 'key', 'still'}
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError('Invalid video trace data.')
        source = value['source']
        if not isinstance(source, dict) or set(source) != {'path', 'name', 'size', 'fingerprint'}:
            raise ValueError('Invalid video trace source.')
        still = value['still']
        if not isinstance(still, dict) or set(still) != {'vertices', 'edges'}:
            raise ValueError('Invalid video trace still frame.')
        if not isinstance(still['vertices'], list) or not isinstance(still['edges'], list):
            raise ValueError('Invalid video trace still frame.')
        settings = TraceSettings.read(value['settings'])
        try:
            model = Model(model_name(source['name']),
                          tuple(tuple(v) for v in still['vertices']),
                          tuple(tuple(e) for e in still['edges']))
        except TypeError as error:
            raise ValueError('Invalid video trace still frame.') from error
        result = cls(source['path'], source['name'], source['size'], source['fingerprint'],
                     value['start'], value['end'], value['fps'], settings, value['key'], model)
        result.validate()
        return result


def model_name(name):
    """The bake's display name: the source file's stem, at most 64 characters."""
    stem = Path(str(name)).stem.strip()[:64].strip()
    return stem or VIDEO_TRACE_OBJECT


def make_trace(path, name, size, fingerprint, start, end, fps, settings, model):
    """Build a trace around a freshly baked model, renaming the bake to the source stem."""
    baked = model_name(name)
    if model.name != baked:
        model = replace(model, name=baked)
    trace = VideoTrace(path, name, size, fingerprint, start, end, fps, settings,
                       bake_key(model), model)
    trace.validate()
    return trace


def with_bake(trace, model):
    """The trace carrying the full bake, when it is the same bake as the stored still."""
    if (bake_key(model) != trace.key or model.edges != trace.model.edges
            or len(model.vertices) != len(trace.model.vertices)):
        raise ValueError('The bake does not match this trace.')
    result = replace(trace, model=model)
    result.validate()  # Also its frame rate and z = 0: a mismatch falls back to the still frame.
    return result


# --- Bake store ---------------------------------------------------------------------------

def store_dir():
    """The per-user bake folder; app_paths is imported here so this module stays import-light."""
    from phosphor.storage import app_paths
    return app_paths.USER_DIR / 'trace-bakes'


def traces_folder(document_path):
    """`<document name> traces` beside the document (same naming rule as media_folder)."""
    document_path = Path(document_path)
    name = document_path.name
    name = name[:-len('.project.json')] if name.endswith('.project.json') else document_path.stem
    return document_path.parent / f'{name} traces'


def bake_document(model):
    return dict(format=BAKE_FORMAT, version=BAKE_VERSION, key=bake_key(model),
                model=model.document())


def _cache_model(key, model):
    with _bakes_lock:
        _bakes[key] = model
        _bakes.move_to_end(key)
        while len(_bakes) > _MAX_CACHE:
            _bakes.popitem(last=False)


def remember_bake(model):
    """Register a bake received from a child without reading its sidecar again."""
    _cache_model(bake_key(model), model)


def write_bake(folder, model):
    """Write `<folder>/<key>.phtrace` atomically; keep a valid existing file. Returns the key."""
    key = bake_key(model)
    folder = Path(folder)
    path = folder / f'{key}{BAKE_SUFFIX}'
    if path.exists():
        try:
            read_bake(path, key)
        except (OSError, ValueError):
            pass
        else:
            _cache_model(key, model)
            return key
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(bake_document(model), allow_nan=False)
    descriptor, temporary = tempfile.mkstemp(prefix='.saving-', suffix=BAKE_SUFFIX, dir=folder)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as target:
            target.write(text)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()
    _cache_model(key, model)
    return key


def read_bake(path, key):
    """Load a sidecar bake, refusing any file whose contents do not hash to `key`."""
    try:
        with open(path, encoding='utf-8') as source:
            value = json.load(source)
    except (OSError, ValueError) as error:
        raise ValueError(f'Could not read trace bake {Path(path).name}.') from error
    if not isinstance(value, dict) or set(value) != {'format', 'version', 'key', 'model'}:
        raise ValueError('Invalid trace bake file.')
    if value['format'] != BAKE_FORMAT or value['version'] != BAKE_VERSION:
        raise ValueError('Unsupported trace bake format.')
    if value['key'] != key:
        raise ValueError('The trace bake key does not match its file name.')
    try:
        model = Model.read(value['model'])
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid trace bake model.') from error
    if model.has_occluder or any(clip.occluder is not None for clip in model.all_clips()):
        raise ValueError('Trace bakes cannot carry model surfaces.')
    if model.animation is None:
        raise ValueError('The trace bake has no animation.')
    if bake_key(model) != key:
        raise ValueError('The trace bake key does not match its model.')
    model.validate()
    return model


def find_bake(key, folders):
    """The cached bake for `key`, else the first readable `<folder>/<key>.phtrace`; None if none."""
    with _bakes_lock:
        model = _bakes.get(key)
        if model is not None: _bakes.move_to_end(key)
    if model is not None:
        return model
    for folder in folders or ():
        if folder is None:
            continue
        path = Path(folder) / f'{key}{BAKE_SUFFIX}'
        try:
            model = read_bake(path, key)
        except (OSError, ValueError):
            continue
        _cache_model(key, model)
        return model
    return None


def clear_cache():
    with _bakes_lock: _bakes.clear()


def cache_size():
    with _bakes_lock: return len(_bakes)


def attach(trace, folders, notices=None):
    """The trace with its bake when one is found; otherwise the still frame plus a notice."""
    if not trace.missing_bake:
        return trace
    model = find_bake(trace.key, folders)
    if model is not None:
        try:
            return with_bake(trace, model)
        except ValueError:
            pass
    if isinstance(notices, list):
        notices.append(f'Video trace {trace.name}: its bake is missing, so it shows its first '
                       'frame. Rebake it from the video.')
    return trace


def save_bakes(traces, folder):
    """Write every trace that still carries its bake; return files written or already present."""
    count = 0
    for trace in traces:
        if trace.missing_bake:
            continue
        write_bake(folder, trace.model)
        count += 1
    return count
