"""Video trace geometry (VT1): mask, strokes and the fixed-topology bake (planning/video-trace.md).

Every frame of a trace bakes to the same stroke slots with fixed point counts, so playback is a
ModelAnimation lookup like an animated 3D model. Nothing here runs on the GUI or audio thread.
"""
from dataclasses import dataclass
from functools import lru_cache
import math
from phosphor.engine.trace_mask import BrushMask

MODES = ('Outline', 'Inner edges', 'Both')
WORK_SIZES = (240, 360, 480, 720)
MIN_POINTS, MAX_POINTS = 64, 4000
MIN_SLOT_POINTS = 8
MAX_STROKES = 32


@dataclass(frozen=True)
class TraceSettings:
    """How a video's frames become strokes. The mask is a brightness threshold until VT2's brush."""
    points: int = 600            # Detail: points per frame over all strokes.
    mode: str = 'Outline'        # Outline, Inner edges or Both.
    min_length: float = .02      # Strokes shorter than this fraction of the frame's long side are dropped.
    smoothing: float = 0.        # 0-1: low-pass across frames, Gaussian sigma 4 × smoothing frames.
    fill_holes: bool = True
    mirror: bool = False
    crop: tuple = (0., 0., 1., 1.)  # x0, y0, x1, y1 as fractions of the frame (y down).
    threshold: float = .5        # Mask: pixels at least this bright (0-1) are inside.
    invert: bool = False         # Mask: dark pixels are inside instead.
    work_size: int = 360         # Long side of the working frame in pixels.
    max_strokes: int = 8         # Stroke slots at most.
    simplify: float = .5         # Douglas-Peucker tolerance in working pixels (0 keeps every point).
    brush: object = None

    def validate(self):
        if self.brush is not None:
            if not isinstance(self.brush, BrushMask): raise ValueError('Invalid brush mask.')
            self.brush.validate()
            if self.threshold != .5 or self.invert is not False:
                raise ValueError('Brush traces require default threshold and invert settings.')
        if type(self.points) is not int or not MIN_POINTS <= self.points <= MAX_POINTS:
            raise ValueError(f'Trace detail must be {MIN_POINTS}-{MAX_POINTS} points.')
        if self.mode not in MODES: raise ValueError('Unknown trace mode.')
        for name, low, high in (('min_length', 0., .5), ('smoothing', 0., 1.), ('threshold', 0., 1.), ('simplify', 0., 4.)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'Trace {name.replace("_", " ")} must be {low:g}-{high:g}.')
        for name in ('fill_holes', 'mirror', 'invert'):
            if type(getattr(self, name)) is not bool: raise ValueError(f'Trace {name.replace("_", " ")} must be on or off.')
        crop = self.crop
        if (not isinstance(crop, tuple) or len(crop) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in crop)
                or crop[2] - crop[0] < .05 or crop[3] - crop[1] < .05):
            raise ValueError('Trace crop must keep at least 5% of the frame each way.')
        if self.work_size not in WORK_SIZES: raise ValueError('Unknown trace working size.')
        if type(self.max_strokes) is not int or not 1 <= self.max_strokes <= MAX_STROKES:
            raise ValueError(f'Trace strokes must be 1-{MAX_STROKES}.')
        if self.max_strokes * MIN_SLOT_POINTS > self.points:
            raise ValueError(f'Trace detail must give each stroke at least {MIN_SLOT_POINTS} points.')

    def document(self):
        return dict(points=self.points, mode=self.mode, min_length=self.min_length, smoothing=self.smoothing,
                    fill_holes=self.fill_holes, mirror=self.mirror, crop=list(self.crop),
                    mask=(dict(kind='threshold', threshold=self.threshold, invert=self.invert)
                          if self.brush is None else self.brush.document()),
                    work_size=self.work_size, max_strokes=self.max_strokes, simplify=self.simplify)

    @classmethod
    def read(cls, value):
        keys = {'points', 'mode', 'min_length', 'smoothing', 'fill_holes', 'mirror', 'crop', 'mask',
                'work_size', 'max_strokes', 'simplify'}
        if not isinstance(value, dict) or set(value) != keys: raise ValueError('Invalid trace settings.')
        mask = value['mask']
        brush = None
        if isinstance(mask, dict) and mask.get('kind') == 'brush':
            brush = BrushMask.read(mask)
            mask = dict(kind='threshold', threshold=.5, invert=False)
        if not isinstance(mask, dict) or set(mask) != {'kind', 'threshold', 'invert'} or mask['kind'] != 'threshold':
            raise ValueError('Unsupported trace mask.')
        if not isinstance(value['crop'], list): raise ValueError('Invalid trace crop.')
        result = cls(value['points'], value['mode'], value['min_length'], value['smoothing'], value['fill_holes'],
                     value['mirror'], tuple(value['crop']), mask['threshold'], mask['invert'], value['work_size'],
                     value['max_strokes'], value['simplify'], brush=brush)
        result.validate()
        return result


import numpy as np
from scipy import ndimage
from scipy.optimize import linear_sum_assignment


# Marching-squares segments per corner case, as pairs of cell-edge indices:
# 0 top, 1 right, 2 bottom, 3 left. Saddle cases 5 and 10 join the diagonal
# True pixels, so they cut off the two diagonal False pixels instead.
_CONTOUR_SEGMENTS = {
    1: ((3, 0),), 2: ((0, 1),), 3: ((3, 1),), 4: ((1, 2),),
    5: ((0, 1), (2, 3)), 6: ((0, 2),), 7: ((2, 3),), 8: ((2, 3),),
    9: ((0, 2),), 10: ((3, 0), (1, 2)), 11: ((1, 2),), 12: ((1, 3),),
    13: ((0, 1),), 14: ((3, 0),),
}


def max_points(frames):
    """The most points per frame a bake of this many frames can hold (ModelAnimation's 16 MB of
    16-bit x, y, z positions): about 1,550 for a full minute at 30 fps."""
    from phosphor.engine.model_animation import MAX_FRAME_BYTES
    return min(MAX_POINTS, MAX_FRAME_BYTES // (6*max(1, int(frames))))


def trace_slots(model):
    """((first, last, closed), ...) of a baked trace: its stroke slots in vertex order. Slots are
    runs of consecutive vertices joined by (i, i+1) edges; a closed slot also has (first, last)."""
    edges = set(model.edges)
    slots, first = [], 0
    count = len(model.vertices)
    for i in range(count):
        if i + 1 == count or (i, i+1) not in edges:
            slots.append((first, i, i > first and (first, i) in edges and i > first + 1))
            first = i + 1
    return tuple(slots)


@lru_cache(maxsize=64)
def trace_route(model):
    """(vertices, edges including connectors, closed route, connector edges) of a baked trace,
    like model_object.model_route, but in slot order: each closed slot is drawn once around from
    its first point, each open slot from its first to its last point, and a connector joins the
    point where the beam leaves a slot to the next slot's first point (the last one back to vertex
    0). An empty slot is collapsed onto that leaving point, so it costs no beam travel."""
    points = np.array(model.vertices, dtype=float)
    points.setflags(write=False)
    drawn = list(model.edges)
    edge_set = set(drawn)
    route, connectors = [], []
    slots = trace_slots(model)
    for k, (first, last, closed) in enumerate(slots):
        route.extend(range(first, last + 1))
        if closed: route.append(first)
        leave = first if closed else last
        target = slots[k + 1][0] if k + 1 < len(slots) else 0
        if leave != target:
            pair = (leave, target)
            if pair not in edge_set and (target, leave) not in edge_set: connectors.append(pair)
    if route[-1] != route[0]: route.append(route[0])  # The next slot's range starts at its target.
    route = np.array(route, dtype=int)
    route.setflags(write=False)
    joined = np.array(connectors, dtype=int).reshape(-1, 2)
    joined.setflags(write=False)
    return points, drawn + connectors, route, joined


def cropped(frame, settings):
    """Crop a frame to the settings' fractional rectangle (y down)."""
    frame = np.asarray(frame)
    if frame.ndim != 2:
        raise ValueError('Trace frames must be 2D grayscale images.')
    height, width = frame.shape
    x0, y0, x1, y1 = settings.crop
    top, bottom = int(round(y0*height)), int(round(y1*height))
    left, right = int(round(x0*width)), int(round(x1*width))
    if bottom <= top or right <= left:
        raise ValueError('Trace crop keeps no pixels.')
    return frame[top:bottom, left:right]


def frame_mask(frame, settings, mask=None):
    """Boolean inside-mask for one frame, thresholded and optionally inverted."""
    settings.validate()
    work = cropped(frame, settings)
    if settings.brush is None:
        if mask is not None: raise ValueError('Threshold traces do not accept supplied masks.')
        inside = work.astype(np.float64)/255. >= settings.threshold
        if settings.invert:
            inside = ~inside
    else:
        if mask is None: raise ValueError('Brush traces require a mask for every frame.')
        mask = np.asarray(mask, dtype=bool)
        if mask.ndim != 2 or mask.shape != np.asarray(frame).shape:
            raise ValueError('Brush masks must match the uncropped frame size.')
        inside = cropped(mask, settings)
    if settings.fill_holes:
        inside = ndimage.binary_fill_holes(inside)
    return inside.astype(bool)


def _edge_vertex(edge, row, column):
    """Doubled pixel-centre coordinates of one cell-edge midpoint."""
    if edge == 0: return (2*column+1, 2*row)
    if edge == 1: return (2*column+2, 2*row+1)
    if edge == 2: return (2*column+1, 2*row+2)
    return (2*column, 2*row+1)


def contours(mask):
    """Closed marching-squares polylines of a 2D mask, in pixel coordinates."""
    mask = np.asarray(mask)
    if mask.ndim != 2:
        raise ValueError('Trace masks must be 2D.')
    if mask.size == 0:
        return []
    padded = np.pad(mask.astype(bool), 1, constant_values=False)
    top_left = padded[:-1, :-1]
    top_right = padded[:-1, 1:]
    bottom_right = padded[1:, 1:]
    bottom_left = padded[1:, :-1]
    case = (top_left.astype(np.uint8) + 2*top_right.astype(np.uint8)
            + 4*bottom_right.astype(np.uint8) + 8*bottom_left.astype(np.uint8))
    rows, columns = np.nonzero((case > 0) & (case < 15))
    adjacency = {}
    for row, column in zip(rows.tolist(), columns.tolist()):
        for first, second in _CONTOUR_SEGMENTS[int(case[row, column])]:
            a = _edge_vertex(first, row, column)
            b = _edge_vertex(second, row, column)
            adjacency.setdefault(a, []).append(b)
            adjacency.setdefault(b, []).append(a)
    used = set()
    result = []
    for start in sorted(adjacency, key=lambda p: (p[1], p[0])):
        if not any((min(start, n), max(start, n)) not in used for n in adjacency[start]):
            continue
        loop = [start]
        current = start
        while True:
            following = None
            for neighbour in adjacency[current]:
                edge = (min(current, neighbour), max(current, neighbour))
                if edge not in used:
                    used.add(edge)
                    following = neighbour
                    break
            if following is None or following == start:
                break
            loop.append(following)
            current = following
        if len(loop) >= 3:
            result.append(np.array([((x-2)*.5, (y-2)*.5) for x, y in loop], dtype=float))
    return result


def inner_edges(gray, mask):
    """Canny edge chains strictly inside an eroded mask (open polylines)."""
    gray = np.asarray(gray)
    mask = np.asarray(mask, dtype=bool)
    if gray.ndim != 2 or mask.shape != gray.shape:
        raise ValueError('Trace inner edges need matching 2D gray and mask.')
    if gray.size == 0 or not mask.any():
        return []
    eroded = ndimage.binary_erosion(mask, iterations=2)
    if not eroded.any():
        return []
    smooth = ndimage.gaussian_filter(gray.astype(np.float64), 1.4, mode='nearest')
    gx = ndimage.sobel(smooth, axis=1, mode='nearest')
    gy = ndimage.sobel(smooth, axis=0, mode='nearest')
    magnitude = np.hypot(gx, gy)
    # Scale hysteresis to the detail that survives inside the mask; the rim
    # gradient would otherwise swamp faint interior lines.
    peak = float(magnitude[eroded].max())
    if peak <= 0.:
        return []
    angle = np.degrees(np.arctan2(gy, gx)) % 180.
    padded = np.pad(magnitude, 1, mode='constant')
    left, right = padded[1:-1, :-2], padded[1:-1, 2:]
    up, down = padded[:-2, 1:-1], padded[2:, 1:-1]
    up_left, down_right = padded[:-2, :-2], padded[2:, 2:]
    up_right, down_left = padded[:-2, 2:], padded[2:, :-2]
    horizontal = (angle < 22.5) | (angle >= 157.5)
    vertical = (angle >= 67.5) & (angle < 112.5)
    diagonal = (angle >= 22.5) & (angle < 67.5)
    anti_diagonal = (angle >= 112.5) & (angle < 157.5)
    keep = ((horizontal & (magnitude >= left) & (magnitude >= right))
            | (vertical & (magnitude >= up) & (magnitude >= down))
            | (diagonal & (magnitude >= up_left) & (magnitude >= down_right))
            | (anti_diagonal & (magnitude >= up_right) & (magnitude >= down_left)))
    low, high = .1*peak, .25*peak
    weak = keep & (magnitude >= low)
    strong = keep & (magnitude >= high)
    labels, count = ndimage.label(weak, structure=np.ones((3, 3), dtype=bool))
    if count:
        good = np.unique(labels[strong])
        good = good[good != 0]
        edges = np.isin(labels, good) if good.size else np.zeros_like(weak)
    else:
        edges = np.zeros_like(weak)
    edges = edges & eroded
    pixels = set((int(r), int(c)) for r, c in np.argwhere(edges))
    if not pixels:
        return []
    neighbours = {}
    for row, column in pixels:
        nearby = []
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                point = (row+dr, column+dc)
                if point in pixels:
                    nearby.append(point)
        neighbours[(row, column)] = sorted(nearby)
    degree = {point: len(nearby) for point, nearby in neighbours.items()}
    junctions = {point for point, value in degree.items() if value > 2}
    visited = set()

    def walk(start):
        line = [start]
        visited.add(start)
        current = start
        while current not in junctions:
            following = None
            for point in neighbours[current]:
                if point not in visited:
                    following = point
                    break
            if following is None or following == start:
                break
            line.append(following)
            visited.add(following)
            current = following
        return line

    polylines = []
    for point in sorted(p for p, value in degree.items() if value == 1):
        if point in visited:
            continue
        line = walk(point)
        if len(line) >= 2:
            polylines.append(line)
    for point in sorted(pixels):
        if point in visited or point in junctions:
            continue
        line = walk(point)
        if len(line) >= 2:
            polylines.append(line)
    return [np.array([(c, r) for r, c in line], dtype=float) for line in polylines]


def _douglas_peucker(points, tolerance):
    """Iterative Douglas-Peucker on an open point array, keeping both ends."""
    count = len(points)
    keep = np.zeros(count, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, count-1)]
    while stack:
        start, end = stack.pop()
        if end <= start+1:
            continue
        chord = points[end] - points[start]
        span = float(np.hypot(chord[0], chord[1]))
        relative = points[start+1:end] - points[start]
        if span == 0.:
            distance = np.hypot(relative[:, 0], relative[:, 1])
        else:
            distance = np.abs(chord[0]*relative[:, 1] - chord[1]*relative[:, 0])/span
        index = int(np.argmax(distance))
        if distance[index] > tolerance:
            middle = start+1+index
            keep[middle] = True
            stack.append((start, middle))
            stack.append((middle, end))
    return points[keep]


def simplify(points, tolerance, closed):
    """Douglas-Peucker simplification, keeping 3 closed or 2 open points."""
    points = np.asarray(points, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2:
        raise ValueError('Trace strokes must be (n, 2) point arrays.')
    if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError('Trace simplify tolerance must be zero or more.')
    if tolerance == 0 or len(points) <= 2:
        return points
    if closed:
        if len(points) < 3:
            return points
        result = _douglas_peucker(np.vstack([points, points[:1]]), float(tolerance))[:-1]
        return result if len(result) >= 3 else points
    return _douglas_peucker(points, float(tolerance))


def stroke_length(points, closed):
    """Arc length of a stroke; a closed stroke includes its closing segment."""
    points = np.asarray(points, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2:
        raise ValueError('Trace strokes must be (n, 2) point arrays.')
    if len(points) < 2:
        return 0.
    length = float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum())
    if closed:
        length += float(np.linalg.norm(points[0] - points[-1]))
    return length


def frame_strokes(frame, settings, mask=None):
    """(closed, open) simplified strokes of one frame, filtered, sorted and trimmed."""
    settings.validate()
    work = cropped(frame, settings)
    long_side = float(max(work.shape))
    mask = frame_mask(frame, settings, mask)
    closed = []
    opened = []
    if settings.mode in ('Outline', 'Both'):
        closed = [simplify(stroke, settings.simplify, True) for stroke in contours(mask)]
    if settings.mode in ('Inner edges', 'Both'):
        opened = [simplify(stroke, settings.simplify, False) for stroke in inner_edges(work, mask)]
    minimum = settings.min_length*long_side
    closed = [stroke for stroke in closed if stroke_length(stroke, True) >= minimum]
    opened = [stroke for stroke in opened if stroke_length(stroke, False) >= minimum]
    closed.sort(key=lambda p: (-stroke_length(p, True), float(p[0, 0]), float(p[0, 1])))
    opened.sort(key=lambda p: (-stroke_length(p, False), float(p[0, 0]), float(p[0, 1])))
    closed = closed[:settings.max_strokes]
    opened = opened[:max(0, settings.max_strokes-len(closed))]
    return closed, opened


def resample(points, count, closed):
    """`count` points evenly spaced by arc length along a stroke."""
    points = np.asarray(points, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 1:
        raise ValueError('Trace strokes must be (n, 2) point arrays.')
    if type(count) is not int or count < 1:
        raise ValueError('Trace point count must be a positive integer.')
    loop = np.vstack([points, points[:1]]) if closed else points
    if len(loop) < 2:
        return np.tile(points[0], (count, 1))
    segment = np.linalg.norm(np.diff(loop, axis=0), axis=1)
    cumulative = np.concatenate(([0.], np.cumsum(segment)))
    total = float(cumulative[-1])
    if total <= 0.:
        return np.tile(points[0], (count, 1))
    if closed:
        targets = total*np.arange(count, dtype=float)/count
    elif count == 1:
        targets = np.zeros(1)
    else:
        targets = total*np.arange(count, dtype=float)/(count-1)
    index = np.searchsorted(cumulative, targets, side='right') - 1
    index = np.clip(index, 0, len(segment)-1)
    lengths = np.where(segment > 0., segment, 1.)
    fraction = np.clip((targets-cumulative[index])/lengths[index], 0., 1.)
    return loop[index] + fraction[:, None]*(loop[index+1]-loop[index])


def _centroid(points):
    return np.asarray(points, dtype=float).mean(axis=0)


def _output_points(points, width, height, mirror=False):
    """Map pixel coordinates into the [-1, 1] output square (y up)."""
    points = np.asarray(points, dtype=float)
    long_side = float(max(width, height))
    scale = 2./long_side if long_side else 1.
    x = (points[:, 0] - width/2.)*scale
    y = -(points[:, 1] - height/2.)*scale
    if mirror:
        x = -x
    return np.column_stack((x, y))


def _signed_area(points):
    x, y = points[:, 0], points[:, 1]
    return .5*float(np.sum(x*np.roll(y, -1) - np.roll(x, -1)*y))


def _best_cycle(current, previous):
    """FFT circular cross-correlation: best shift and its score."""
    count = len(current)
    a = np.fft.rfft(current, axis=0)
    b = np.fft.rfft(previous, axis=0)
    correlation = np.fft.irfft(np.conj(a)*b, n=count, axis=0).sum(axis=1)
    # correlation[k] matches current advanced by -k; reverse it so index k is
    # the amount np.roll(current, -k) applies.
    scores = np.concatenate(([correlation[0]], correlation[:0:-1]))
    best = float(scores.max())
    tolerance = 1e-9*max(1., abs(best))
    shift = int(np.flatnonzero(scores >= best-tolerance)[0])
    return shift, best


def _correspondence(current, previous, floor):
    """Centred mismatch and centroid jump, in symmetric radius units."""
    centre = current.mean(axis=0)
    before = previous.mean(axis=0)
    a, b = current-centre, previous-before
    count = len(current)
    scale = max(math.sqrt(np.einsum('ij,ij->', a, a)/count),
                math.sqrt(np.einsum('ij,ij->', b, b)/count), floor)
    delta = a-b
    q = math.sqrt(np.einsum('ij,ij->', delta, delta)/count)/scale
    return q, float(np.linalg.norm(centre-before))/scale


def _morph_weight(q):
    """Blend towards local projections only when uniform correspondence is poor."""
    return .5*float(np.clip((q-.1)/.2, 0., 1.))


def _warp_closed(points, previous, shift, reverse, weight):
    """Project into local arc windows and blend while preserving circular spacing."""
    if reverse:
        # Reversing the uniform samples starts at original sample n-1, not sample 0.
        points = np.vstack((points[:1], points[:0:-1]))
    loop = np.vstack((points, points[:1]))
    vectors = np.diff(loop, axis=0)
    lengths = np.linalg.norm(vectors, axis=1)
    cumulative = np.concatenate(([0.], np.cumsum(lengths)))
    length = float(cumulative[-1])
    count = len(previous)
    if length <= 0.:
        return np.tile(points[0], (count, 1))
    targets = (np.arange(count, dtype=float)+shift+int(reverse))*length/count
    # Three copies let every window straddle the seam without a special case.
    valid = lengths > 0.
    starts = np.concatenate([cumulative[:-1][valid]+cycle*length for cycle in (-1, 0, 1)])
    spans = np.tile(lengths[valid], 3)
    origins = np.tile(points[valid], (3, 1))
    directions = np.tile(vectors[valid], (3, 1))
    wrapped = targets % length
    low, high = wrapped-length/8., wrapped+length/8.
    first = np.searchsorted(starts+spans, low, side='left')
    end = np.searchsorted(starts, high, side='right')
    window = int((end-first).max())
    displacement = np.empty(count)
    # Bound temporary arrays for detailed, unsimplified source contours.
    batch = max(1, 262144//window)
    for begin in range(0, count, batch):
        stop = min(count, begin+batch)
        candidates = first[begin:stop, None]+np.arange(window)
        usable = candidates < end[begin:stop, None]
        candidates = np.minimum(candidates, len(starts)-1)
        base, vector = origins[candidates], directions[candidates]
        span, start = spans[candidates], starts[candidates]
        relative = previous[begin:stop, None, :]-base
        along = np.einsum('ijk,ijk->ij', relative, vector)/span
        along = np.clip(along, np.maximum(0., low[begin:stop, None]-start),
                        np.minimum(span, high[begin:stop, None]-start))
        delta = relative-(along/span)[:, :, None]*vector
        distance = np.einsum('ijk,ijk->ij', delta, delta)
        distance[~usable] = np.inf
        nearest = distance.argmin(axis=1)
        rows = np.arange(stop-begin)
        positions = start[rows, nearest]+along[rows, nearest]
        displacement[begin:stop] = positions-wrapped[begin:stop]
    parameters = targets+weight*np.clip(displacement, -length/8., length/8.)
    gaps = np.diff(np.concatenate((parameters, parameters[:1]+length)))
    minimum = .25*length/count
    if np.any(gaps < minimum):
        slack = np.maximum(gaps-minimum, 0.)
        gaps = minimum+slack*((length-count*minimum)/slack.sum())
        parameters = parameters[0]+np.concatenate(([0.], np.cumsum(gaps[:-1])))
    parameters %= length
    segment = np.searchsorted(cumulative, parameters, side='right')-1
    segment = np.clip(segment, 0, len(lengths)-1)
    fraction = (parameters-cumulative[segment])/np.where(lengths[segment] > 0., lengths[segment], 1.)
    return loop[segment]+fraction[:, None]*vectors[segment]


def _assign_counts(lengths, total, minimum):
    """Apportion `total` points by length, at least `minimum` each, exact sum."""
    count = len(lengths)
    spare = total - minimum*count
    weights = np.asarray(lengths, dtype=float)
    if not np.isfinite(weights).all() or weights.sum() <= 0.:
        weights = np.ones(count)
    quotas = spare*weights/weights.sum()
    floors = np.floor(quotas).astype(int)
    result = minimum + floors
    leftover = total - int(result.sum())
    order = sorted(range(count), key=lambda i: (-float(quotas[i]-floors[i]), i))
    for index in order[:leftover]:
        result[index] += 1
    return result


def bake_frames(frames, fps, settings, name='Video trace', progress=None, cancel=None, *, masks=None):
    """Bake grayscale frames into a fixed-topology animated wireframe Model."""
    frames = [np.asarray(frame) for frame in frames]
    if len(frames) < 2:
        raise ValueError('A video trace needs at least two frames.')
    shape = frames[0].shape
    if any(frame.ndim != 2 or frame.shape != shape for frame in frames):
        raise ValueError('Trace frames must be 2D images of one size.')
    try:
        fps = float(fps)
    except (TypeError, ValueError):
        raise ValueError('Trace frame rate must be positive.') from None
    if not math.isfinite(fps) or fps <= 0.:
        raise ValueError('Trace frame rate must be positive.')
    settings.validate()
    total = len(frames)
    if settings.brush is None:
        if masks is not None: raise ValueError('Threshold traces do not accept supplied masks.')
    elif masks is None or len(masks) != total:
        raise ValueError('Brush traces require a mask for every frame.')
    if settings.points > max_points(total):
        raise ValueError(f'At this length a trace holds at most {max_points(total):,} points per frame. '
                         'Lower the detail or shorten the trace.')
    traced = []
    for index, frame in enumerate(frames):
        if cancel is not None and cancel():
            raise ValueError('Trace cancelled.')
        closed, opened = frame_strokes(frame, settings, None if masks is None else masks[index])
        traced.append((closed, opened))
        if progress is not None:
            progress(index+1, total)
    sources = [index for index, (closed, opened) in enumerate(traced) if closed or opened]
    if not sources:
        if settings.brush is not None:
            raise ValueError('Nothing was traced: paint the mask on more of the subject or lower the minimum length.')
        raise ValueError('Nothing was traced: adjust the threshold, crop or minimum length.')
    first = sources[0]
    last = None
    for index in range(total):
        if traced[index][0] or traced[index][1]:
            last = index
        else:
            traced[index] = traced[last if last is not None else first]
    work = cropped(frames[0], settings)
    height, width = work.shape
    closed_slots = max(len(closed) for closed, _ in traced)
    open_slots = max(len(opened) for _, opened in traced)
    slots = closed_slots + open_slots
    if slots*MIN_SLOT_POINTS > settings.points:
        raise ValueError('Trace detail is too low for this many strokes.')
    slot_strokes = [[None]*slots for _ in range(total)]
    centres = np.tile(np.array([width/2., height/2.]), (slots, 1))
    lengths = np.zeros(slots)
    length_sums = np.zeros(slots)
    fill_counts = np.zeros(slots, dtype=int)
    for index in range(total):
        closed, opened = traced[index]
        for offset, size, items, is_closed in ((0, closed_slots, closed, True),
                                              (closed_slots, open_slots, opened, False)):
            if not items or size == 0:
                continue
            if index == 0:
                assignment = list(range(len(items)))
            else:
                columns = np.arange(offset, offset+size)
                centres_now = np.array([_centroid(stroke) for stroke in items])
                lengths_now = np.array([stroke_length(stroke, is_closed) for stroke in items])
                cost = np.empty((len(items), size))
                for row in range(len(items)):
                    cost[row] = (np.linalg.norm(centres[columns] - centres_now[row], axis=1)
                                 + .25*np.abs(lengths_now[row] - lengths[columns]))
                rows, cols = linear_sum_assignment(cost)
                assignment = [None]*len(items)
                for row, column in zip(rows, cols):
                    assignment[row] = int(column)
            for row, stroke in enumerate(items):
                slot = offset + assignment[row]
                value = stroke_length(stroke, is_closed)
                slot_strokes[index][slot] = stroke
                centres[slot] = _centroid(stroke)
                lengths[slot] = value
                length_sums[slot] += value
                fill_counts[slot] += 1
    means = np.where(fill_counts > 0, length_sums/np.maximum(fill_counts, 1), 0.)
    counts = _assign_counts(means, settings.points, MIN_SLOT_POINTS)
    resampled = [[None]*slots for _ in range(total)]
    breaks = np.ones((total, slots), dtype=bool)
    floor = 2*2./max(width, height)
    for slot in range(slots):
        is_closed = slot < closed_slots
        count = int(counts[slot])
        previous = None
        for index in range(total):
            stroke = slot_strokes[index][slot]
            if stroke is None:
                previous = None
                continue
            arrival = None
            if previous is None and index > 0:
                before = next((k for k in range(slot-1, -1, -1)
                               if resampled[index][k] is not None), None)
                if before is not None:
                    arrival = resampled[index][before][0 if before < closed_slots else -1]
            output = _output_points(resample(stroke, count, is_closed), width, height)
            if is_closed:
                if previous is None:
                    if _signed_area(output) < 0.:
                        output = output[::-1]
                    start = (int(np.lexsort((output[:, 1], output[:, 0]))[0]) if arrival is None
                             else int(np.argmin(np.sum((output-arrival)**2, axis=1))))
                    output = np.roll(output, -start, axis=0)
                else:
                    shift, score = _best_cycle(output, previous)
                    reverse_shift, reverse_score = _best_cycle(output[::-1], previous)
                    tolerance = 1e-9*max(1., abs(score), abs(reverse_score))
                    if reverse_score > score+tolerance:
                        output = np.roll(output[::-1], -reverse_shift, axis=0)
                        shift, reverse = reverse_shift, True
                    else:
                        output = np.roll(output, -shift, axis=0)
                        reverse = False
                    q, jump = _correspondence(output, previous, floor)
                    weight = _morph_weight(q)
                    if weight > 0.:
                        output = _warp_closed(_output_points(stroke, width, height), previous,
                                              shift, reverse, weight)
                        q, jump = _correspondence(output, previous, floor)
            else:
                if previous is None:
                    flip = ((output[-1][0], output[-1][1]) < (output[0][0], output[0][1])
                            if arrival is None else
                            np.sum((output[-1]-arrival)**2) < np.sum((output[0]-arrival)**2))
                    if flip:
                        output = output[::-1]
                else:
                    direct = float(np.sum((output-previous)**2))
                    flipped = float(np.sum((output[::-1]-previous)**2))
                    if flipped < direct:
                        output = output[::-1]
                    q, jump = _correspondence(output, previous, floor)
            if previous is not None:
                breaks[index, slot] = q > .6 or jump > 2.
            resampled[index][slot] = output
            previous = output
    baked = np.zeros((total, settings.points, 3), dtype=float)
    offsets = np.concatenate(([0], np.cumsum(counts)))
    offset = 0
    for slot in range(slots):
        count = int(counts[slot])
        for index in range(total):
            output = resampled[index][slot]
            if output is None:
                continue
            baked[index, offset:offset+count, 0] = -output[:, 0] if settings.mirror else output[:, 0]
            baked[index, offset:offset+count, 1] = output[:, 1]
        offset += count
    np.clip(baked[:, :, :2], -1., 1., out=baked[:, :, :2])
    if settings.smoothing > 0.:
        for slot in range(slots):
            filled = np.array([row[slot] is not None for row in resampled])
            starts = np.flatnonzero(filled & breaks[:, slot])
            for start in starts:
                end = start+1
                while end < total and filled[end] and not breaks[end, slot]:
                    end += 1
                if end > start+1:
                    run = baked[start:end, offsets[slot]:offsets[slot+1], :2]
                    run[:] = ndimage.gaussian_filter1d(run, 4.*settings.smoothing,
                                                       axis=0, mode='nearest')
        np.clip(baked[:, :, :2], -1., 1., out=baked[:, :, :2])
    for index in range(total):
        first_filled = next(slot for slot in range(slots) if resampled[index][slot] is not None)
        for slot in range(slots):
            if resampled[index][slot] is not None:
                continue
            # Re-anchor on final coordinates, including an already anchored empty predecessor.
            leave = offsets[slot-1] if slot-1 < closed_slots else offsets[slot]-1
            anchor = baked[index, offsets[first_filled] if slot == 0 else leave]
            baked[index, offsets[slot]:offsets[slot+1]] = anchor
    edges = []
    offset = 0
    for slot in range(slots):
        count = int(counts[slot])
        for point in range(count-1):
            edges.append((offset+point, offset+point+1))
        if slot < closed_slots:
            edges.append((offset, offset+count-1))
        offset += count
    duration = (total-1)/fps
    for _ in range(10000):
        if int(np.ceil(duration*fps)) + 1 == total:
            break
        duration = float(np.nextafter(duration, -np.inf))
    else:
        raise ValueError('Invalid animation duration.')
    from phosphor.engine.model_animation import ModelAnimation
    from phosphor.engine.model_object import Model
    payload = ModelAnimation.from_frames(baked, fps, duration)
    model = Model(name, vertices=tuple(tuple(float(x) for x in point) for point in payload.frames[0]),
                  edges=tuple(edges), animation=payload)
    model.validate()
    return model
