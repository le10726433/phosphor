"""Saved, bounded brush keyframes, independent of the tracer and Qt."""
from dataclasses import dataclass
import base64
import math
import zlib

import numpy as np

MAX_KEYFRAMES = 240
MIN_SIDE, MAX_SIDE = 16, 1024
MAX_MASK_BYTES = 2*2**20
TRACKERS = ('flow', 'sam2-half', 'sam2-full')


@dataclass(frozen=True)
class MaskKey:
    time: float
    width: int
    height: int
    data: bytes

    def _size(self):
        try:
            finite = type(self.time) in (float, int) and math.isfinite(float(self.time))
        except OverflowError:
            finite = False
        if (type(self.time) not in (float, int) or self.time < 0
                or not finite):
            raise ValueError('Mask time must be finite and zero or more seconds.')
        if any(type(v) is not int or not MIN_SIDE <= v <= MAX_SIDE for v in (self.width, self.height)):
            raise ValueError(f'Mask sides must be {MIN_SIDE}-{MAX_SIDE} pixels.')
        if type(self.data) is not bytes:
            raise ValueError('Invalid compressed mask data.')
        return (self.width*self.height+7)//8

    def _inflate(self):
        size = self._size()
        try:
            stream = zlib.decompressobj()
            raw = stream.decompress(self.data, size+1)
            if len(raw) != size or not stream.eof or stream.unused_data or stream.unconsumed_tail:
                raise ValueError('Invalid mask data length.')
            return raw
        except zlib.error:
            raise ValueError('Invalid compressed mask data.') from None

    def validate(self):
        self._inflate()

    @classmethod
    def from_mask(cls, time, mask):
        mask = np.asarray(mask, dtype=bool)
        if mask.ndim != 2:
            raise ValueError('Masks must be 2D images.')
        height, width = mask.shape
        result = cls(time, width, height, zlib.compress(np.packbits(mask.ravel()).tobytes(), 9))
        result.validate()
        return result

    def mask(self):
        result = np.unpackbits(np.frombuffer(self._inflate(), dtype=np.uint8))[:self.width*self.height]
        result = result.astype(bool).reshape(self.height, self.width)
        result.setflags(write=False)
        return result


@dataclass(frozen=True)
class BrushMask:
    keyframes: tuple
    tracker: str = 'flow'

    @property
    def data_bytes(self):
        return sum(len(key.data) for key in self.keyframes)

    def validate(self):
        if self.__dict__.get('_valid'):
            return
        if self.tracker not in TRACKERS or not isinstance(self.tracker, str):
            raise ValueError('Unknown mask tracker.')
        if type(self.keyframes) is not tuple or not 1 <= len(self.keyframes) <= MAX_KEYFRAMES:
            raise ValueError(f'A brush mask needs 1-{MAX_KEYFRAMES} keyframes.')
        if any(not isinstance(key, MaskKey) for key in self.keyframes):
            raise ValueError('Invalid mask keyframe.')
        sizes = [key._size() for key in self.keyframes]
        if sum(sizes) > MAX_KEYFRAMES*((MAX_SIDE**2+7)//8):
            raise ValueError('Inflated masks are too large.')
        if self.data_bytes > MAX_MASK_BYTES:
            raise ValueError('Compressed masks are too large.')
        if any(b.time-a.time < 1e-6 for a, b in zip(self.keyframes, self.keyframes[1:])):
            raise ValueError('Mask keyframes must have increasing, distinct times.')
        for key in self.keyframes:
            key.validate()
        object.__setattr__(self, '_valid', True)

    def document(self):
        self.validate()
        return dict(kind='brush', tracker=self.tracker, keyframes=[
            dict(time=k.time, width=k.width, height=k.height, data=base64.b64encode(k.data).decode('ascii'))
            for k in self.keyframes])

    @classmethod
    def read(cls, value):
        try:
            if not isinstance(value, dict) or set(value) != {'kind', 'tracker', 'keyframes'} or value['kind'] != 'brush':
                raise ValueError('Invalid brush mask.')
            items = value['keyframes']
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_KEYFRAMES:
                raise ValueError('Invalid mask keyframes.')
            keys = []
            for item in items:
                if not isinstance(item, dict) or set(item) != {'time', 'width', 'height', 'data'}:
                    raise ValueError('Invalid mask keyframe.')
                data = item['data']
                if not isinstance(data, str) or len(data) > 4*((MAX_MASK_BYTES+2)//3):
                    raise ValueError('Invalid encoded mask data.')
                keys.append(MaskKey(item['time'], item['width'], item['height'], base64.b64decode(data, validate=True)))
            result = cls(tuple(keys), value['tracker'])
            result.validate()
            return result
        except (TypeError, OverflowError, UnicodeError):
            raise ValueError('Invalid brush mask.') from None


def resize_mask(mask, width, height):
    """Resize with pixel-centred nearest neighbours."""
    mask = np.asarray(mask, dtype=bool)
    if mask.ndim != 2 or not all(mask.shape) or type(width) is not int or type(height) is not int or min(width, height) < 1:
        raise ValueError('Invalid mask size.')
    rows = np.floor((np.arange(height)+.5)*mask.shape[0]/height).astype(int)
    columns = np.floor((np.arange(width)+.5)*mask.shape[1]/width).astype(int)
    return mask[rows[:, None], columns]


def index_of(time, start, fps, count):
    """Nearest frame index for a source time, or None outside the range."""
    index = int(round((time-start)*fps))
    return index if 0 <= index < count else None
