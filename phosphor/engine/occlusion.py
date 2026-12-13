"""Self-occlusion of wire edges in their final screen frame.

Rasterise frontmost triangle keys, then compare edge samples with containing
neighbouring owners. Larger keys are nearer. Pure geometry; the optional Numba worker never
blocks first use, and the NumPy path uses the same arithmetic and run filter.
"""
import gc
import hashlib
import math
import os
import threading
import types
from collections import OrderedDict, namedtuple
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager

import numpy as np

THREADS = min(8, max(1, (os.cpu_count() or 1)//2))
PARALLEL_MIN_TRIANGLES = 256
_scratch_local = threading.local()  # Per calling thread: kernel buffers and its band pool.
_setup_kernel = _raster_rows_kernel = _classify_edges_kernel = None

ENABLED = os.environ.get('PHOSPHOR_NUMBA', '1') != '0'  # Optional acceleration.
PERSPECTIVE_FLOOR = .05  # Perspective near-plane clamp.
GRID = 256  # Ordinary grid width.
DENSE_GRID = 512  # Dense mesh grid width.
DENSE_TRIANGLES = 2000  # Ordinary grid triangle limit.
SAMPLES_PER_PIXEL = 2  # Edge sampling density.
MIN_SAMPLES = 2  # Short edge sample floor.
MAX_SAMPLES_FACTOR = 4  # Sample cap relative to grid width.
BIAS_RELATIVE = 1e-6  # Global depth tolerance.
SLOPE_BIAS = 1e-3  # Plane slope tolerance in pixels.
CONTAIN_TOL = 1e-6  # Sample containment tolerance relative to pixel area.
TILE = 8  # Coarse triangle index width in pixels.
MIN_RUN = 2  # Interior run hysteresis.
MAX_SPLITS = 4  # Maximum transitions per edge.
VISIBILITY_CACHE_ENTRIES = 64  # LRU entry bound.
VISIBILITY_CACHE_BYTES = 16*2**20  # LRU result byte bound.
Splits = namedtuple('Splits', 'keys start fractions hidden grid')
WeightedSplits = namedtuple('WeightedSplits', 'keys start fractions hidden grid weights')
_condition = threading.Condition()
_thread = _kernel = _settle_kernel = _version = None
_merge_kernel = None
_prepare_kernel = _gather_kernel = None
_reason = None if ENABLED else 'Numba disabled by PHOSPHOR_NUMBA=0'
_fallback_calls = 0
_cache = OrderedDict()
_cache_lock = threading.Lock()
_edges_memo, _edges_memo_lock = OrderedDict(), threading.Lock()
EDGES_MEMO_ENTRIES = 64
_hits = _misses = _cache_bytes = 0
_local = threading.local()
_latest = OrderedDict()
LATEST_ENTRIES = 64
_playback_misses = 0


def realtime_calls(): return getattr(_local, 'calls', 0)
def borrows(): return getattr(_local, 'borrows', 0)
def count_borrow(): _local.borrows = borrows() + 1
def owner_scope(): return getattr(_local, 'scope', None)


@contextmanager
def scoped(value):
    previous = owner_scope()
    _local.scope = value
    try: yield
    finally: _local.scope = previous


@contextmanager
def feeding():
    # Off-realtime work that fills the borrow store for playback (the lookahead and Play's first sample).
    previous = getattr(_local, 'feeding', False)
    _local.feeding = True
    try: yield
    finally: _local.feeding = previous


def begin_playback():
    global _playback_misses
    with _cache_lock:
        _latest.clear(); _playback_misses = 0


def playback_misses():
    with _cache_lock: return _playback_misses


def count_playback_miss():
    global _playback_misses
    with _cache_lock: _playback_misses += 1


def _remember(owner, edges, result):
    if owner is None: return
    if not getattr(_local, 'feeding', False):
        from phosphor.engine import noise_loops
        if not noise_loops.realtime(): return
    _latest[owner] = (edges.copy(), result)
    _latest.move_to_end(owner)
    while len(_latest) > LATEST_ENTRIES: _latest.popitem(last=False)


def depth_keys(z, camera=None):
    """Return linear or reciprocal depth, with larger values nearer."""
    z = np.asarray(z, dtype=np.float64)
    if camera is None:
        return z
    if not camera > 0:
        raise ValueError('camera must be positive')
    return 1. / np.maximum(camera-z, PERSPECTIVE_FLOOR*camera)


def _edge_runs(classes, first, n, cuts, states, counts, e):
    """Filter interior runs and write bounded transitions for one edge."""
    for target in (True, False):
        j = 0
        while j < n:
            end = j+1
            value = classes[first+j]
            while end < n and classes[first+end] == value:
                end += 1
            if j > 0 and end < n and value == target and end-j < MIN_RUN:
                for q in range(j, end):
                    classes[first+q] = not target
            j = end
    while True:
        transitions = 0
        best, length = -1, n+1
        j = 0
        while j < n:
            end = j+1
            while end < n and classes[first+end] == classes[first+j]:
                end += 1
            if end < n:
                transitions += 1
            if j > 0 and end < n and end-j < length:
                best, length = j, end-j
            j = end
        if transitions <= MAX_SPLITS:
            break
        for j in range(best, best+length):
            classes[first+j] = not classes[first+j]
    count = 0
    any_hidden = classes[first]
    states[e, 0] = classes[first]
    for j in range(1, n):
        any_hidden = any_hidden or classes[first+j]
        if classes[first+j] != classes[first+j-1]:
            cuts[e, count] = j/n
            count += 1
            states[e, count] = classes[first+j]
    counts[e] = count if any_hidden else -1


def _triangle(v, keys, faces, t, ox, oy, h, r, planes, bounds):
    a, b, c = faces[t, 0], faces[t, 1], faces[t, 2]
    x0, y0, k0 = v[a, 0], v[a, 1], keys[a]
    x1, y1, k1 = v[b, 0], v[b, 1], keys[b]
    x2, y2, k2 = v[c, 0], v[c, 1], keys[c]
    area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
    if abs(area) <= 1e-12*h*h:
        return False
    gx = ((k1-k0)*(y2-y0)-(k2-k0)*(y1-y0))/area
    gy = ((k2-k0)*(x1-x0)-(k1-k0)*(x2-x0))/area
    planes[t, 0], planes[t, 1], planes[t, 2] = x0, y0, k0
    planes[t, 3], planes[t, 4] = gx, gy
    bounds[t, 0] = max(0, math.ceil((min(x0, x1, x2)-ox)/h-.5))
    bounds[t, 1] = min(r-1, math.floor((max(x0, x1, x2)-ox)/h-.5))
    bounds[t, 2] = max(0, math.ceil((min(y0, y1, y2)-oy)/h-.5))
    bounds[t, 3] = min(r-1, math.floor((max(y0, y1, y2)-oy)/h-.5))
    return True


def _setup(v, keys, faces, ox, oy, h, r, planes, bounds, tile_count, tile_r, valid):
    nt = tile_r//TILE
    for t in range(len(faces)):
        valid[t] = _triangle(v, keys, faces, t, ox, oy, h, r, planes, bounds)
        if not valid[t]:
            continue
        a, b, c = faces[t, 0], faces[t, 1], faces[t, 2]
        x0, y0, k0, gx, gy = planes[t]
        x1, y1 = v[b, 0], v[b, 1]
        x2, y2 = v[c, 0], v[c, 1]
        il = min(max(math.floor((min(x0, x1, x2)-h-ox)/(TILE*h)), 0), nt-1)
        ih = min(max(math.floor((max(x0, x1, x2)+h-ox)/(TILE*h)), 0), nt-1)
        jl = min(max(math.floor((min(y0, y1, y2)-h-oy)/(TILE*h)), 0), nt-1)
        jh = min(max(math.floor((max(y0, y1, y2)+h-oy)/(TILE*h)), 0), nt-1)
        for j in range(jl, jh+1):
            for i in range(il, ih+1):
                tile_count[j*nt+i] += 1


def _raster_rows(v, faces, ox, oy, h, r, planes, bounds, depth, owner, valid, j0, j1):
    for t in range(len(faces)):
        if not valid[t]:
            continue
        x0, y0, k0, gx, gy = planes[t]
        x1, y1 = v[faces[t, 1], 0], v[faces[t, 1], 1]
        x2, y2 = v[faces[t, 2], 0], v[faces[t, 2], 1]
        area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
        s = 1. if area > 0 else -1.
        tol = 1e-9*abs(area)
        for j in range(max(j0, bounds[t, 2]), min(j1, bounds[t, 3]+1)):
            cy = oy+(j+.5)*h
            for i in range(bounds[t, 0], bounds[t, 1]+1):
                cx = ox+(i+.5)*h
                w0 = s*((x2-x1)*(cy-y1)-(y2-y1)*(cx-x1))
                w1 = s*((x0-x2)*(cy-y2)-(y0-y2)*(cx-x2))
                w2 = s*((x1-x0)*(cy-y0)-(y1-y0)*(cx-x0))
                if w0 >= -tol and w1 >= -tol and w2 >= -tol:
                    kc = k0+gx*(cx-x0)+gy*(cy-y0)
                    p = j*r+i
                    if kc > depth[p]:
                        depth[p], owner[p] = kc, t


def _classify_edges(v, faces, p, keys, edges, ox, oy, h, r, span, planes, owner,
              depth, offsets, classes, suspects, found, e0, e1):
    for e in range(e0, e1):
        a, b = edges[e, 0], edges[e, 1]
        dx, dy, dk = p[b, 0]-p[a, 0], p[b, 1]-p[a, 1], keys[b]-keys[a]
        first, n = offsets[e], offsets[e+1]-offsets[e]
        for j in range(n):
            f = (j+.5)/n
            sx, sy, sk = p[a, 0]+f*dx, p[a, 1]+f*dy, keys[a]+f*dk
            # Clamped before the integer cast: a sample far outside the grid can't overflow it.
            i0 = math.floor(min(max((sx-ox)/h-.5, -2.), r+1.))
            j0 = math.floor(min(max((sy-oy)/h-.5, -2.), r+1.))
            hidden = False
            seen0, seen1, seen2 = -1, -1, -1
            for q in range(4):
                i, jj = i0+q%2, j0+q//2
                if i < 0 or i >= r or jj < 0 or jj >= r:
                    continue
                t = owner[jj*r+i]
                if t < 0 or t == seen0 or t == seen1 or t == seen2:
                    continue
                if q == 0:
                    seen0 = t
                elif q == 1:
                    seen1 = t
                elif q == 2:
                    seen2 = t
                x0, y0, k0, gx, gy = planes[t]
                x1, y1 = v[faces[t, 1], 0], v[faces[t, 1], 1]
                x2, y2 = v[faces[t, 2], 0], v[faces[t, 2], 1]
                area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
                s = 1. if area > 0 else -1.
                tol = CONTAIN_TOL*h*h
                w0 = s*((x2-x1)*(sy-y1)-(y2-y1)*(sx-x1))
                w1 = s*((x0-x2)*(sy-y2)-(y0-y2)*(sx-x2))
                w2 = s*((x1-x0)*(sy-y0)-(y1-y0)*(sx-x0))
                if w0 >= -tol and w1 >= -tol and w2 >= -tol:
                    kf = k0+gx*(sx-x0)+gy*(sy-y0)
                    bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(abs(gx)+abs(gy))
                    if kf > sk+bias:
                        hidden = True
                        break
            classes[first+j] = hidden
            if not hidden:
                suspect = True
                for q in range(4):
                    i, jj = i0+q%2, j0+q//2
                    if i < 0 or i >= r or jj < 0 or jj >= r:
                        suspect = False
                        break
                    pixel = jj*r+i
                    t = owner[pixel]
                    if t < 0:
                        suspect = False
                        break
                    bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(abs(planes[t, 3])+abs(planes[t, 4]))
                    if not depth[pixel] > sk+bias:
                        suspect = False
                        break
                if suspect:
                    suspects[found[0]] = first+j
                    found[0] += 1


def _scratch(name, shape, dtype=np.float64, fill=None):
    buffers = getattr(_scratch_local, 'buffers', None)
    if buffers is None:
        buffers = _scratch_local.buffers = {}
    a = buffers.get(name)
    if a is None or a.shape[0] < shape[0]:
        capacity = shape[0] if a is None else max(shape[0], 2*a.shape[0])
        a = buffers[name] = np.empty((capacity, *shape[1:]), dtype=dtype)
    a = a[:shape[0]]
    if fill is not None:
        a.fill(fill)
    return a


def _bands(pool, function, arguments):
    jobs = [pool.submit(function, *a) for a in arguments[1:]] if pool else []
    try:
        function(*arguments[0])
    finally:
        # Drain every job before scratch can be reused, including on failure.
        wait(jobs)
        for job in jobs:
            job.result()


def _compute(v, vk, faces, p, pk, edges, ox, oy, h, r, span, planes,
             bounds, depth, owner, offsets, tile_count, tile_r, classes, suspects, found):
    bands = max(1, int(THREADS)) if len(faces) >= PARALLEL_MIN_TRIANGLES else 1
    pool = None
    if bands > 1:
        if getattr(_scratch_local, 'workers', None) != bands-1:
            old = getattr(_scratch_local, 'pool', None)
            if old is not None:
                old.shutdown()
            _scratch_local.pool = ThreadPoolExecutor(max_workers=bands-1, thread_name_prefix='occlusion')
            _scratch_local.workers = bands-1
        pool = _scratch_local.pool
    valid = _scratch('valid', (len(faces),), bool)
    _setup_kernel(v, vk, faces, ox, oy, h, r, planes, bounds, tile_count, tile_r, valid)
    rows = [(v, faces, ox, oy, h, r, planes, bounds, depth, owner, valid,
             int(k*r//bands), int((k+1)*r//bands)) for k in range(bands)]
    _bands(pool, _raster_rows_kernel, rows)
    ends = [0]+[int(np.searchsorted(offsets, k*int(offsets[-1])/bands))
                for k in range(1, bands)]+[len(edges)]
    counters = _scratch('band_found', (bands,), np.int64, 0)
    arguments = [(v, faces, p, pk, edges, ox, oy, h, r, span, planes, owner,
                  depth, offsets, classes, suspects[int(offsets[ends[k]]):int(offsets[ends[k+1]])],
                  counters[k:k+1], ends[k], ends[k+1]) for k in range(bands)]
    _bands(pool, _classify_edges_kernel, arguments)
    n = 0
    for k in range(bands):
        start, count = int(offsets[ends[k]]), int(counters[k])
        # Forward compaction: destination never reaches a later band's region.
        suspects[n:n+count] = suspects[start:start+count]
        n += count
    found[0] = n


def _tiles(v, faces, ox, oy, h, r):
    # Index valid padded triangle boxes to bound suspect searches.
    nt = r//TILE
    xy = v[faces][:, :, :2]
    x0, y0 = xy[:, 0].T
    x1, y1 = xy[:, 1].T
    x2, y2 = xy[:, 2].T
    valid = np.flatnonzero(abs((x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)) > 1e-12*h*h)
    xy = xy[valid]
    lo = np.clip(np.floor((xy.min(axis=1)-h-[ox, oy])/(TILE*h)), 0, nt-1).astype(np.int64)
    hi = np.clip(np.floor((xy.max(axis=1)+h-[ox, oy])/(TILE*h)), 0, nt-1).astype(np.int64)
    width = hi[:, 0]-lo[:, 0]+1
    sizes = width*(hi[:, 1]-lo[:, 1]+1)
    starts = np.r_[0, np.cumsum(sizes, dtype=np.int64)]
    triangle = np.repeat(np.arange(len(valid), dtype=np.int64), sizes)
    local = np.arange(starts[-1], dtype=np.int64)-starts[triangle]
    tile = (lo[triangle, 1]+local//width[triangle])*nt+lo[triangle, 0]+local%width[triangle]
    order = np.argsort(tile, kind='stable')
    return (np.r_[0, np.cumsum(np.bincount(tile, minlength=nt*nt), dtype=np.int64)],
            valid[triangle[order]])


def _settle(v, faces, p, keys, edges, ox, oy, h, r, span, planes, offsets,
            classes, suspects, found, tile_start, tile_tris, cuts, states, counts,
            tile_count, cursor):
    # Resolve suspect samples against bounded triangles before filtering runs.
    nt = r//TILE
    if found[0] > 0 and len(cursor) > 0:
        tile_start[0] = 0
        for tile in range(nt*nt):
            tile_start[tile+1] = tile_start[tile]+tile_count[tile]
            cursor[tile] = tile_start[tile]
        for t in range(len(faces)):
            x0, y0 = v[faces[t, 0], 0], v[faces[t, 0], 1]
            x1, y1 = v[faces[t, 1], 0], v[faces[t, 1], 1]
            x2, y2 = v[faces[t, 2], 0], v[faces[t, 2], 1]
            area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
            if abs(area) <= 1e-12*h*h:
                continue
            il = min(max(math.floor((min(x0, x1, x2)-h-ox)/(TILE*h)), 0), nt-1)
            ih = min(max(math.floor((max(x0, x1, x2)+h-ox)/(TILE*h)), 0), nt-1)
            jl = min(max(math.floor((min(y0, y1, y2)-h-oy)/(TILE*h)), 0), nt-1)
            jh = min(max(math.floor((max(y0, y1, y2)+h-oy)/(TILE*h)), 0), nt-1)
            for j in range(jl, jh+1):
                for i in range(il, ih+1):
                    tile = j*nt+i
                    tile_tris[cursor[tile]] = t
                    cursor[tile] += 1
    e = 0
    for q in range(found[0]):
        sample = suspects[q]
        while offsets[e+1] <= sample:
            e += 1
        j, n = sample-offsets[e], offsets[e+1]-offsets[e]
        a, b = edges[e, 0], edges[e, 1]
        dx, dy, dk = p[b, 0]-p[a, 0], p[b, 1]-p[a, 1], keys[b]-keys[a]
        f = (j+.5)/n
        sx, sy, sk = p[a, 0]+f*dx, p[a, 1]+f*dy, keys[a]+f*dk
        i = math.floor(min(max((sx-ox)/(TILE*h), 0.), nt-1.))
        jj = math.floor(min(max((sy-oy)/(TILE*h), 0.), nt-1.))
        tile = jj*nt+i
        for index in range(tile_start[tile], tile_start[tile+1]):
            t = tile_tris[index]
            x0, y0, k0, gx, gy = planes[t]
            x1, y1 = v[faces[t, 1], 0], v[faces[t, 1], 1]
            x2, y2 = v[faces[t, 2], 0], v[faces[t, 2], 1]
            # Within a pixel of the triangle's box only: for a sliver, the containment tolerance alone reaches
            # pixels past the triangle, and the result would depend on where the tiles fall.
            if (sx < min(x0, x1, x2)-h or sx > max(x0, x1, x2)+h or
                    sy < min(y0, y1, y2)-h or sy > max(y0, y1, y2)+h):
                continue
            area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
            s = 1. if area > 0 else -1.
            tol = CONTAIN_TOL*h*h
            w0 = s*((x2-x1)*(sy-y1)-(y2-y1)*(sx-x1))
            w1 = s*((x0-x2)*(sy-y2)-(y0-y2)*(sx-x2))
            w2 = s*((x1-x0)*(sy-y0)-(y1-y0)*(sx-x0))
            if w0 >= -tol and w1 >= -tol and w2 >= -tol:
                kf = k0+gx*(sx-x0)+gy*(sy-y0)
                bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(abs(gx)+abs(gy))
                if kf > sk+bias:
                    classes[sample] = True
                    break
    for e in range(len(edges)):
        first, n = offsets[e], offsets[e+1]-offsets[e]
        for j in range(n):
            if classes[first+j]:
                _edge_runs(classes, first, n, cuts, states, counts, e)
                break


def _settle_numpy(v, faces, p, keys, edges, ox, oy, h, r, span, planes, offsets,
                  classes, suspects, found, tile_start, tile_tris, cuts, states, counts):
    # Only suspects need scalar searches; select edges for filtering in whole arrays.
    nt = r//TILE
    e = 0
    for q in range(found[0]):
        sample = suspects[q]
        while offsets[e+1] <= sample:
            e += 1
        j, n = sample-offsets[e], offsets[e+1]-offsets[e]
        a, b = edges[e, 0], edges[e, 1]
        dx, dy, dk = p[b, 0]-p[a, 0], p[b, 1]-p[a, 1], keys[b]-keys[a]
        f = (j+.5)/n
        sx, sy, sk = p[a, 0]+f*dx, p[a, 1]+f*dy, keys[a]+f*dk
        i = math.floor(min(max((sx-ox)/(TILE*h), 0.), nt-1.))
        jj = math.floor(min(max((sy-oy)/(TILE*h), 0.), nt-1.))
        tile = jj*nt+i
        for index in range(tile_start[tile], tile_start[tile+1]):
            t = tile_tris[index]
            x0, y0, k0, gx, gy = planes[t]
            x1, y1 = v[faces[t, 1], 0], v[faces[t, 1], 1]
            x2, y2 = v[faces[t, 2], 0], v[faces[t, 2], 1]
            # Within a pixel of the triangle's box only: for a sliver, the containment tolerance alone reaches
            # pixels past the triangle, and the result would depend on where the tiles fall.
            if (sx < min(x0, x1, x2)-h or sx > max(x0, x1, x2)+h or
                    sy < min(y0, y1, y2)-h or sy > max(y0, y1, y2)+h):
                continue
            area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
            s = 1. if area > 0 else -1.
            tol = CONTAIN_TOL*h*h
            w0 = s*((x2-x1)*(sy-y1)-(y2-y1)*(sx-x1))
            w1 = s*((x0-x2)*(sy-y2)-(y0-y2)*(sx-x2))
            w2 = s*((x1-x0)*(sy-y0)-(y1-y0)*(sx-x0))
            if w0 >= -tol and w1 >= -tol and w2 >= -tol:
                kf = k0+gx*(sx-x0)+gy*(sy-y0)
                bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(abs(gx)+abs(gy))
                if kf > sk+bias:
                    classes[sample] = True
                    break
    ns = np.diff(offsets)
    edge_of_sample = np.repeat(np.arange(len(edges)), ns)
    for e in np.unique(edge_of_sample[classes]):
        _edge_runs(classes, offsets[e], ns[e], cuts, states, counts, e)


def _numpy(v, vk, faces, p, pk, edges, ox, oy, h, r, span, planes,
           bounds, depth, owner, offsets, classes, suspects, found):
    for t in range(len(faces)):
        if not _triangle(v, vk, faces, t, ox, oy, h, r, planes, bounds):
            continue
        x0, y0, k0, gx, gy = planes[t]
        x1, y1 = v[faces[t, 1], :2]
        x2, y2 = v[faces[t, 2], :2]
        area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
        s = 1. if area > 0 else -1.
        tol = 1e-9*abs(area)
        il, ih, jl, jh = bounds[t]
        ii, jj = np.meshgrid(np.arange(il, ih+1), np.arange(jl, jh+1))
        cx, cy = ox+(ii+.5)*h, oy+(jj+.5)*h
        w0 = s*((x2-x1)*(cy-y1)-(y2-y1)*(cx-x1))
        w1 = s*((x0-x2)*(cy-y2)-(y0-y2)*(cx-x2))
        w2 = s*((x1-x0)*(cy-y0)-(y1-y0)*(cx-x0))
        kc = k0+gx*(cx-x0)+gy*(cy-y0)
        idx = jj*r+ii
        keep = (w0 >= -tol) & (w1 >= -tol) & (w2 >= -tol) & (kc > depth[idx])
        depth[idx[keep]], owner[idx[keep]] = kc[keep], t
    ns = np.diff(offsets)
    ee = np.repeat(np.arange(len(edges)), ns)
    f = (np.arange(len(classes))-np.repeat(offsets[:-1], ns)+.5)/ns[ee]
    a, b = edges[ee, 0], edges[ee, 1]
    sx = p[a, 0]+f*(p[b, 0]-p[a, 0])
    sy = p[a, 1]+f*(p[b, 1]-p[a, 1])
    sk = pk[a]+f*(pk[b]-pk[a])
    i0 = np.floor(np.minimum(np.maximum((sx-ox)/h-.5, -2.), r+1.)).astype(np.int64)
    j0 = np.floor(np.minimum(np.maximum((sy-oy)/h-.5, -2.), r+1.)).astype(np.int64)
    seen = []
    tol = CONTAIN_TOL*h*h
    for candidate in range(4):
        ii, jj = i0+candidate%2, j0+candidate//2
        inside = (ii >= 0) & (ii < r) & (jj >= 0) & (jj < r)
        owners = np.full(len(classes), -1, dtype=np.int64)
        q = np.flatnonzero(inside)
        owners[q] = owner[jj[q]*r+ii[q]]
        keep = (owners >= 0) & ~classes
        for previous in seen:
            keep &= owners != previous
        if candidate < 3:
            seen.append(owners)
        q = np.flatnonzero(keep)
        t = owners[q]
        x0, y0, k0, gx, gy = planes[t].T
        x1, y1 = v[faces[t, 1], :2].T
        x2, y2 = v[faces[t, 2], :2].T
        area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
        s = np.where(area > 0, 1., -1.)
        w0 = s*((x2-x1)*(sy[q]-y1)-(y2-y1)*(sx[q]-x1))
        w1 = s*((x0-x2)*(sy[q]-y2)-(y0-y2)*(sx[q]-x2))
        w2 = s*((x1-x0)*(sy[q]-y0)-(y1-y0)*(sx[q]-x0))
        kf = k0+gx*(sx[q]-x0)+gy*(sy[q]-y0)
        bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(np.abs(gx)+np.abs(gy))
        classes[q] = (w0 >= -tol) & (w1 >= -tol) & (w2 >= -tol) & (kf > sk[q]+bias)
    suspect = ~classes
    for candidate in range(4):
        ii, jj = i0+candidate%2, j0+candidate//2
        inside = (ii >= 0) & (ii < r) & (jj >= 0) & (jj < r)
        suspect &= inside
        q = np.flatnonzero(suspect)
        pixel = jj[q]*r+ii[q]
        t = owner[pixel]
        suspect[q[t < 0]] = False
        q, pixel, t = q[t >= 0], pixel[t >= 0], t[t >= 0]
        bias = BIAS_RELATIVE*span+SLOPE_BIAS*h*(np.abs(planes[t, 3])+np.abs(planes[t, 4]))
        suspect[q] &= depth[pixel] > sk[q]+bias
    q = np.flatnonzero(suspect)
    found[0] = len(q)
    suspects[:len(q)] = q


def _result(keys, start, fractions, hidden, r):
    arrays = [np.array(a, dtype=d, copy=True) for a, d in
              zip((keys, start, fractions, hidden), (np.int64, np.int64, np.float64, bool))]
    for a in arrays:
        a.flags.writeable = False
    return Splits(*arrays, r)


def _visibility(points, occluder, faces, edges, camera=None, use_kernel=False, settle=True):
    """Uncached entry for exact kernel/reference comparisons."""
    # Writable C arrays only: the kernel was compiled for exactly these types, and a read-only or
    # strided array (a model's cached faces) would make Numba compile another one on first use.
    p, v = (np.require(a, np.float64, ('C', 'W')) for a in (points, occluder))
    faces, edges = (np.require(a, np.int64, ('C', 'W')) for a in (faces, edges))
    return _visibility_arrays(p, v, faces, edges, camera, use_kernel, settle)


def _prologue_numpy(p, v, edges, camera, r):
    xmin, ymin = v[:, :2].min(axis=0)
    xmax, ymax = v[:, :2].max(axis=0)
    span = max(xmax-xmin, ymax-ymin)
    if span == 0:
        return _result([], [0], [], [], r)
    pad = span*1e-6
    ox, oy, h = xmin-pad, ymin-pad, (span+2*pad)/r
    pk, vk = (np.require(depth_keys(a[:, 2], camera), np.float64, ('C', 'W')) for a in (p, v))
    keyspan = max(pk.max(), vk.max())-min(pk.min(), vk.min())
    delta = p[edges[:, 1], :2]-p[edges[:, 0], :2]
    length = np.sqrt(delta[:, 0]*delta[:, 0]+delta[:, 1]*delta[:, 1])
    length = np.where(np.isfinite(length), length, 0.)  # Non-finite edges get the minimum samples.
    ns = np.clip(np.ceil(SAMPLES_PER_PIXEL*length/h), MIN_SAMPLES, MAX_SAMPLES_FACTOR*r).astype(np.int64)
    offsets = np.r_[0, np.cumsum(ns)]
    return pk, vk, offsets, ox, oy, h, keyspan


def _prepare(p, v, edges, camera, use_camera, r, pk, vk, offsets, planes, bounds,
             depth, owner, cuts, states, counts, found, tile_count, out):
    # The two grids are the large fills; the caller fills the small buffers (fewer loops keep _compile's time down).
    for i in range(len(depth)):
        depth[i], owner[i] = -math.inf, -1
    offsets[0], out[4] = 0, 0.
    finite = True
    lo, hi = math.inf, -math.inf
    f = PERSPECTIVE_FLOOR*camera
    for i in range(len(p)+len(v)):
        z = p[i, 2] if i < len(p) else v[i-len(p), 2]
        if use_camera:
            d = camera-z
            m = f if d < f else d
            z = math.inf if m == 0 else 1./m
        if i < len(p): pk[i] = z
        else: vk[i-len(p)] = z
        if not math.isfinite(z): finite = False
        lo, hi = min(lo, z), max(hi, z)
    if not len(v) or not len(p): return
    xmin, ymin = v[0, 0], v[0, 1]
    xmax, ymax = xmin, ymin
    for i in range(len(v)):
        x, y = v[i, 0], v[i, 1]
        if not math.isfinite(x) or not math.isfinite(y): finite = False
        xmin, xmax = min(xmin, x), max(xmax, x)
        ymin, ymax = min(ymin, y), max(ymax, y)
    span = max(xmax-xmin, ymax-ymin)
    pad = span*1e-6
    h = (span+2*pad)/r
    if not finite or not math.isfinite(span) or not math.isfinite(h) or span == 0 or h == 0: return
    out[0], out[1], out[2], out[3], out[4] = xmin-pad, ymin-pad, h, hi-lo, 1.
    for i in range(len(edges)):
        a, b = edges[i, 0], edges[i, 1]
        dx, dy = p[b, 0]-p[a, 0], p[b, 1]-p[a, 1]
        length = math.sqrt(dx*dx+dy*dy)
        if not math.isfinite(length): length = 0.
        x = SAMPLES_PER_PIXEL*length/h
        if x > MAX_SAMPLES_FACTOR*r: x = MAX_SAMPLES_FACTOR*r
        c = int(x)
        if c < x: c += 1
        offsets[i+1] = offsets[i]+max(MIN_SAMPLES, c)


def _prepare_numpy(p, v, edges, camera, use_camera, r, pk, vk, offsets, planes, bounds,
                   depth, owner, cuts, states, counts, found, tile_count, out):
    depth.fill(-np.inf); owner.fill(-1)
    offsets[0], out[4] = 0, 0.
    pk[:] = depth_keys(p[:, 2], camera if use_camera else None)
    vk[:] = depth_keys(v[:, 2], camera if use_camera else None)
    if not len(p) or not len(v): return
    xmin, ymin = v[:, :2].min(axis=0)
    xmax, ymax = v[:, :2].max(axis=0)
    span = max(xmax-xmin, ymax-ymin)
    pad = span*1e-6
    h = (span+2*pad)/r
    if (not np.isfinite([xmin, xmax, ymin, ymax, span, h, pk.min(), pk.max(), vk.min(), vk.max()]).all()
            or span == 0 or h == 0): return
    out[:] = xmin-pad, ymin-pad, h, max(pk.max(), vk.max())-min(pk.min(), vk.min()), 1.
    delta = p[edges[:, 1], :2]-p[edges[:, 0], :2]
    length = np.sqrt(delta[:, 0]*delta[:, 0]+delta[:, 1]*delta[:, 1])
    length = np.where(np.isfinite(length), length, 0.)
    ns = np.clip(np.ceil(SAMPLES_PER_PIXEL*length/h), MIN_SAMPLES, MAX_SAMPLES_FACTOR*r).astype(np.int64)
    offsets[1:] = np.cumsum(ns)


def _gather(edges, counts, cuts, states, keys, start, fractions, hidden, order, sizes):
    # The planner's edges (edges_to_test) come in strictly ascending key order; any other order, duplicates included,
    # sets sizes[0] = -1 and the caller sorts with the NumPy twin, today's argsort (keeping a sort out of here keeps
    # _compile's time down).
    m, previous = 0, -1
    for i in range(len(edges)):
        if counts[i] < 0: continue
        key = (edges[i, 0] << 32) | edges[i, 1]
        if m and key <= previous:
            sizes[0] = -1
            return
        previous = key
        order[m] = i
        m += 1
    nf, nh = 0, 0
    start[0] = 0
    for j in range(m):
        i = order[j]
        keys[j] = (edges[i, 0] << 32) | edges[i, 1]
        n = counts[i]
        for k in range(n): fractions[nf+k] = cuts[i, k]
        for k in range(n+1): hidden[nh+k] = states[i, k]
        nf += n; nh += n+1
        start[j+1] = nf
    sizes[0], sizes[1], sizes[2] = m, nf, nh


def _gather_numpy(edges, counts, cuts, states, keys, start, fractions, hidden, order, sizes):
    keep = np.flatnonzero(counts >= 0)
    k = (edges[keep, 0] << 32) | edges[keep, 1]
    sort = np.argsort(k)
    keep, k = keep[sort], k[sort]
    m = len(keep)
    order[:m] = keep
    keys[:m] = k
    n = counts[keep]
    f = cuts[keep][np.arange(MAX_SPLITS)[None, :] < n[:, None]]
    h = states[keep][np.arange(MAX_SPLITS+1)[None, :] <= n[:, None]]
    start[:m+1] = np.r_[0, np.cumsum(n)]
    fractions[:len(f)] = f
    hidden[:len(h)] = h
    sizes[:] = m, len(f), len(h)


def _visibility_arrays(p, v, faces, edges, camera, use_kernel, settle):
    r = GRID if len(faces) <= DENSE_TRIANGLES else DENSE_GRID
    if not len(faces) or not len(edges) or not len(v):
        return _result([], [0], [], [], r)
    # Preserve validation order for invalid cameras (zero span returns before depth_keys).
    if camera is not None and not camera > 0:
        return _prologue_numpy(p, v, edges, camera, r)
    if use_kernel and _kernel is None:
        # As before the compiled prologue: a zero span still returns its empty result, then a missing kernel raises.
        prologue = _prologue_numpy(p, v, edges, camera, r)
        if isinstance(prologue, Splits): return prologue
        raise RuntimeError('occlusion kernel is not ready')
    e, k = len(edges), len(faces)
    planes = _scratch('planes', (k, 5), fill=0)
    bounds = _scratch('bounds', (k, 4), np.int64, 0)
    depth = _scratch(('depth', r), (r*r,))  # Filled by prepare.
    owner = _scratch(('owner', r), (r*r,), np.int64)
    found = _scratch('found', (1,), np.int64, 0)
    cuts = _scratch('cuts', (e, MAX_SPLITS), fill=0)
    states = _scratch('states', (e, MAX_SPLITS+1), bool, False)
    counts = _scratch('counts', (e,), np.int64, -1)
    tile_count = _scratch('tile_count', ((r//TILE)*(r//TILE),), np.int64, 0)
    pk, vk = _scratch('pk', (len(p),)), _scratch('vk', (len(v),))
    offsets = _scratch('offsets', (e+1,), np.int64)
    out = _scratch('prepare_out', (5,))
    prepare = _prepare_kernel if use_kernel else _prepare_numpy
    prepare(p, v, edges, float(camera) if camera is not None else 0., camera is not None,
            r, pk, vk, offsets, planes, bounds, depth, owner, cuts, states, counts, found, tile_count, out)
    if out[4]:
        ox, oy, h, keyspan = (float(out[i]) for i in range(4))
    else:
        prologue = _prologue_numpy(p, v, edges, camera, r)
        if isinstance(prologue, Splits): return prologue
        pk, vk, offsets, ox, oy, h, keyspan = prologue
    classes = _scratch('classes', (int(offsets[-1]),), bool, False)
    suspects = _scratch('suspects', (int(offsets[-1]),), np.int64)
    run = _kernel if use_kernel else _numpy
    if run is None:
        raise RuntimeError('occlusion kernel is not ready')
    # The private 'all' reference uses one tile containing every valid triangle.
    tile_r = TILE if settle == 'all' else r
    if use_kernel:
        scratch = (tile_count, tile_r)
    else:
        scratch = ()
    run(v, vk, faces, p, pk, edges, ox, oy, h, r, keyspan, planes, bounds,
        depth, owner, offsets, *scratch, classes, suspects, found)
    if use_kernel and found[0] and settle:
        nt = tile_r//TILE
        tile_start = _scratch('tile_start', (nt*nt+1,), np.int64, 0)
        tile_tris = _scratch('tile_tris', (int(tile_count.sum()),), np.int64)
        cursor = _scratch('cursor', (nt*nt,), np.int64)
    else:
        tile_start, tile_tris = (_tiles(v, faces, ox, oy, h, tile_r) if not use_kernel and found[0] and settle else
                                 (_scratch('tile_start', ((r//TILE)*(r//TILE)+1,), np.int64, 0),
                                  _scratch('tile_tris', (0,), np.int64)))
        if use_kernel:
            cursor = tile_tris  # Empty scratch; no CSR is needed without suspects.
    finish = _settle_kernel if use_kernel else _settle_numpy
    scratch = (tile_count, cursor) if use_kernel else ()
    finish(v, faces, p, pk, edges, ox, oy, h, tile_r, keyspan, planes, offsets,
           classes, suspects, found, tile_start, tile_tris, cuts, states, counts, *scratch)
    keys = _scratch('gather_keys', (e,), np.int64)
    start = _scratch('gather_start', (e+1,), np.int64)
    fractions = _scratch('gather_fractions', (e*MAX_SPLITS,))
    hidden = _scratch('gather_hidden', (e*(MAX_SPLITS+1),), bool)
    order = _scratch('gather_order', (e,), np.int64)
    sizes = _scratch('gather_sizes', (3,), np.int64)
    gather = _gather_kernel if use_kernel else _gather_numpy
    gather(edges, counts, cuts, states, keys, start, fractions, hidden, order, sizes)
    if sizes[0] < 0: _gather_numpy(edges, counts, cuts, states, keys, start, fractions, hidden, order, sizes)
    m, nf, nh = (int(x) for x in sizes)
    return _result(keys[:m], start[:m+1], fractions[:nf], hidden[:nh], r)


def _visibility_kernel(points, occluder, faces, edges, camera=None, owner=None):
    return _visibility(points, occluder, faces, edges, camera, use_kernel=True)


def _visibility_fallback(points, occluder, faces, edges, camera=None, owner=None):
    return _visibility(points, occluder, faces, edges, camera, use_kernel=False)


def _digest(arrays, camera, r):
    digest = hashlib.blake2b(digest_size=16)
    for a in arrays:
        digest.update(np.asarray(a.shape, dtype=np.int64).tobytes())
        digest.update(memoryview(a))
    digest.update(repr((None if camera is None else float(camera), r)).encode('ascii'))
    return digest.digest()


def visibility(points, occluder, faces, edges, camera=None, owner=None):
    """Return cached hidden intervals of unique undirected edges."""
    global _hits, _misses, _cache_bytes, _fallback_calls
    from phosphor.engine import noise_loops
    realtime = owner is not None and noise_loops.realtime()
    if realtime: _local.calls = realtime_calls() + 1
    arrays = [np.require(a, d, ('C', 'W')) for a, d in
              zip((points, occluder, faces, edges), (np.float64, np.float64, np.int64, np.int64))]
    r = GRID if len(arrays[2]) <= DENSE_TRIANGLES else DENSE_GRID
    key = _digest(arrays, camera, r)
    with _cache_lock:
        if key in _cache:
            _hits += 1
            _cache.move_to_end(key)
            _remember(owner, arrays[3], _cache[key])
            return _cache[key]
        _misses += 1
        latest = _latest.get(owner) if realtime else None
        if latest is not None and np.array_equal(latest[0], arrays[3]):
            _local.borrows = borrows() + 1
            return latest[1]
    warm_up()
    with _condition:
        ready = _kernel is not None
        if not ready:
            _fallback_calls += 1
    result = _visibility_arrays(*arrays, camera, ready, True)
    size = sum(a.nbytes for a in result[:4])
    with _cache_lock:
        _remember(owner, arrays[3], result)
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        if size <= VISIBILITY_CACHE_BYTES:
            _cache[key] = result
            _cache_bytes += size
            while len(_cache) > VISIBILITY_CACHE_ENTRIES or _cache_bytes > VISIBILITY_CACHE_BYTES:
                _, old = _cache.popitem(last=False)
                _cache_bytes -= sum(a.nbytes for a in old[:4])
    return result


def cache_info():
    with _cache_lock:
        return dict(hits=_hits, misses=_misses, entries=len(_cache), bytes=_cache_bytes)


def cache_clear():
    global _hits, _misses, _cache_bytes
    with _cache_lock:
        _cache.clear()
        _latest.clear()
        _hits = _misses = _cache_bytes = 0
    with _edges_memo_lock:
        _edges_memo.clear()


def fallback_calls():
    with _condition:
        return _fallback_calls


def _compile():
    global _kernel, _settle_kernel, _version, _reason
    global _setup_kernel, _raster_rows_kernel, _classify_edges_kernel, _merge_kernel
    global _prepare_kernel, _gather_kernel
    collecting = gc.isenabled()
    gc.disable()
    try:
        import numba
        ns = dict(globals())
        for f in (_edge_runs, _triangle, _setup, _raster_rows, _classify_edges, _settle, _merge,
                  _prepare, _gather):
            ns[f.__name__] = numba.njit(nogil=True)(types.FunctionType(f.__code__, ns, f.__name__))
        v = np.array([[x, y, z] for z in (-1., 1.) for y in (-1., 1.) for x in (-1., 1.)])
        faces = np.array([[0, 1, 3], [0, 3, 2], [4, 5, 7], [4, 7, 6]], dtype=np.int64)
        # Warm the dispatcher without publishing it to other callers yet.
        def kernel(v, vk, faces, p, pk, edges, ox, oy, h, r, span, planes,
                   bounds, depth, owner, offsets, tile_count, tile_r, classes, suspects, found):
            valid = np.empty(len(faces), dtype=bool)
            ns['_setup'](v, vk, faces, ox, oy, h, r, planes, bounds, tile_count, tile_r, valid)
            ns['_raster_rows'](v, faces, ox, oy, h, r, planes, bounds, depth, owner, valid, 0, r)
            ns['_classify_edges'](v, faces, p, pk, edges, ox, oy, h, r, span, planes, owner,
                                  depth, offsets, classes, suspects, found, 0, len(edges))
        r, e, k = GRID, 1, len(faces)
        tile_count = np.zeros((r//TILE)*(r//TILE), dtype=np.int64)
        ns['_prepare'](v, v, np.array([[0, 1]], dtype=np.int64), 0., False, r,
                       np.empty(len(v)), np.empty(len(v)), np.empty(e+1, dtype=np.int64),
                       np.empty((k, 5)), np.empty((k, 4), dtype=np.int64), np.empty(r*r),
                       np.empty(r*r, dtype=np.int64), np.empty((e, MAX_SPLITS)),
                       np.empty((e, MAX_SPLITS+1), dtype=bool), np.empty(e, dtype=np.int64),
                       np.empty(1, dtype=np.int64), tile_count, np.empty(5))
        ns['_gather'](np.array([[0, 1]], dtype=np.int64), np.zeros(e, dtype=np.int64),
                      np.zeros((e, MAX_SPLITS)), np.zeros((e, MAX_SPLITS+1), dtype=bool),
                      np.empty(e, dtype=np.int64), np.empty(e+1, dtype=np.int64),
                      np.empty(e*MAX_SPLITS), np.empty(e*(MAX_SPLITS+1), dtype=bool),
                      np.empty(e, dtype=np.int64), np.empty(3, dtype=np.int64))
        kernel(v, v[:, 2].copy(), faces, v, v[:, 2].copy(), np.array([[0, 1]], dtype=np.int64),
               -1.000002, -1.000002, 2.000004/r, r, 2., np.zeros((k, 5)),
               np.zeros((k, 4), dtype=np.int64), np.full(r*r, -np.inf),
               np.full(r*r, -1, dtype=np.int64), np.array([0, 2], dtype=np.int64),
               tile_count, r,
               np.zeros(2, dtype=bool), np.empty(2, dtype=np.int64), np.zeros(1, dtype=np.int64))
        finish = ns['_settle']
        finish(v, faces, v, v[:, 2].copy(), np.array([[0, 1]], dtype=np.int64),
               -1.000002, -1.000002, 2.000004/r, r, 2., np.zeros((k, 5)),
               np.array([0, 2], dtype=np.int64), np.zeros(2, dtype=bool),
               np.empty(2, dtype=np.int64), np.zeros(1, dtype=np.int64),
               np.zeros((r//TILE)*(r//TILE)+1, dtype=np.int64), np.empty(0, dtype=np.int64),
               np.zeros((e, MAX_SPLITS)), np.zeros((e, MAX_SPLITS+1), dtype=bool),
               np.full(e, -1, dtype=np.int64), tile_count, np.empty(0, dtype=np.int64))
        finish(v, faces, v, v[:, 2].copy(), np.array([[0, 1]], dtype=np.int64),
               -1.000002, -1.000002, 2.000004/r, r, 2., np.zeros((k, 5)),
               np.array([0, 2], dtype=np.int64), np.zeros(2, dtype=bool),
               np.zeros(2, dtype=np.int64), np.ones(1, dtype=np.int64),
               np.zeros(len(tile_count)+1, dtype=np.int64), np.empty(tile_count.sum(), dtype=np.int64),
               np.zeros((e, MAX_SPLITS)), np.zeros((e, MAX_SPLITS+1), dtype=bool),
               np.full(e, -1, dtype=np.int64), tile_count, np.empty(len(tile_count), dtype=np.int64))
        merge = ns['_merge']
        merge(1, np.array([0], dtype=np.int64), np.array([0, 1], dtype=np.int64),
              np.array([0, 0], dtype=np.int64), np.array([0, 2], dtype=np.int64),
              np.empty(0, dtype=np.float64), np.array([0, 0], dtype=np.int64),
              np.array([True]), np.array([0, 1], dtype=np.int64),
              np.zeros(1, dtype=np.int64), np.zeros(1, dtype=bool),
              np.zeros(1, dtype=np.int64), np.zeros(1, dtype=np.int64),
              np.zeros(1, dtype=np.int64), np.empty(1, dtype=np.int64),
              np.empty(2, dtype=np.int64), np.empty(0, dtype=np.float64),
              np.empty(1, dtype=np.int64), np.empty(3, dtype=np.int64))
        with _condition:
            _prepare_kernel, _gather_kernel = ns['_prepare'], ns['_gather']
            _setup_kernel, _raster_rows_kernel = ns['_setup'], ns['_raster_rows']
            _classify_edges_kernel, _merge_kernel = ns['_classify_edges'], merge
            _version, _kernel, _settle_kernel = numba.__version__, _compute, finish
    except Exception as error:
        with _condition:
            _reason = f'{type(error).__name__}: {error}'
    finally:
        if collecting:
            gc.enable()
        with _condition:
            _condition.notify_all()


def warm_up():
    """Start optional compilation on a daemon thread."""
    global _thread
    with _condition:
        if ENABLED and _reason is None and _thread is None:
            _thread = threading.Thread(target=_compile, name='occlusion-jit', daemon=True)
            _thread.start()


def ensure_compiled(timeout=None):
    """Wait for compilation to finish, fail, or reach the timeout."""
    warm_up()
    with _condition:
        _condition.wait_for(lambda: _kernel is not None or _reason is not None, timeout)
        return _kernel is not None


def status():
    with _condition:
        return dict(numba=_version, ready=_kernel is not None, reason=_reason)


def _keys(a, b):
    return (np.minimum(a, b) << 32) | np.maximum(a, b)


def edges_to_test(route, connectors):
    """Unique closed-route edges, excluding connectors and zero steps."""
    if not (isinstance(route, np.ndarray) and isinstance(connectors, np.ndarray)
            and not route.flags.writeable and not connectors.flags.writeable):
        return _edges_to_test(route, connectors)
    key = (id(route), id(connectors))
    with _edges_memo_lock:
        hit = _edges_memo.get(key)
        if hit is not None and hit[0] is route and hit[1] is connectors:
            _edges_memo.move_to_end(key); return hit[2]
    result = _edges_to_test(route, connectors); result.setflags(write=False)
    with _edges_memo_lock:
        _edges_memo[key] = (route, connectors, result)
        while len(_edges_memo) > EDGES_MEMO_ENTRIES: _edges_memo.popitem(last=False)
    return result


def _edges_to_test(route, connectors):
    route = np.asarray(route, dtype=np.int64)
    connectors = np.asarray(connectors, dtype=np.int64).reshape(-1, 2)
    if len(route) < 2:
        return np.empty((0, 2), dtype=np.int64)
    a, b = route, np.roll(route, -1)
    keys = np.unique(_keys(a[a != b], b[a != b]))
    keys = np.setdiff1d(keys, _keys(connectors[:, 0], connectors[:, 1]), assume_unique=False)
    return np.column_stack((keys >> 32, keys & 0xffffffff))


def split_values(values, splits):
    """Interpolate per-vertex values at split vertices."""
    values = np.asarray(values)
    key = np.repeat(splits.keys, np.diff(splits.start))
    a, b = key >> 32, key & 0xffffffff
    f = splits.fractions if values.ndim == 1 else splits.fractions[:, None]
    return values[a]+f*(values[b]-values[a])


def expand_route(route, splits, base):
    """Insert shared split vertices and return hidden travel steps."""
    route = np.asarray(route, dtype=np.int64)
    steps = max(0, len(route)-1)
    if not len(splits.keys) or not steps:
        return route, np.zeros(steps, dtype=bool)
    a, b = route[:-1], route[1:]
    key = _keys(a, b)
    s = np.minimum(np.searchsorted(splits.keys, key), len(splits.keys)-1)
    found = splits.keys[s] == key
    n = np.where(found, np.diff(splits.start)[s], 0)
    offsets = np.r_[0, np.cumsum(n+1)]
    step = np.repeat(np.arange(steps), n+1)
    local = np.arange(offsets[-1])-offsets[step]
    forward = a[step] < b[step]
    q = splits.start[s[step]]+np.where(forward, local-1, n[step]-local)
    result = np.empty(offsets[-1]+1, dtype=np.int64)
    result[:-1] = np.where(local == 0, a[step], base+q)
    result[-1] = route[-1]
    interval = splits.start[s[step]]+s[step]+np.where(forward, local, n[step]-local)
    hidden = found[step] & splits.hidden[interval]
    return result, hidden


def _merge(m, keys, key_off, start, start_off, frac, frac_off, hidden, hid_off,
           p, present, head, end, hbase, out_keys, out_start, out_frac, out_visible, counts):
    for g in range(m):
        p[g] = 0
    nk = nc = ni = 0
    out_start[0] = 0
    while True:
        k = 0
        found = False
        for g in range(m):
            if p[g] < key_off[g+1]-key_off[g]:
                value = keys[key_off[g]+p[g]]
                if not found or value < k:
                    k, found = value, True
        if not found:
            break
        for g in range(m):
            if p[g] < key_off[g+1]-key_off[g] and keys[key_off[g]+p[g]] == k:
                present[g] = True
                s0 = start[start_off[g]+p[g]]
                head[g] = frac_off[g]+s0
                end[g] = frac_off[g]+start[start_off[g]+p[g]+1]
                hbase[g] = hid_off[g]+s0+p[g]
                p[g] += 1
            else:
                present[g] = False
        c0, i0 = nc, ni
        visible = 0
        for g in range(m):
            if not present[g] or not hidden[hbase[g]]:
                visible += 1
        out_visible[ni] = visible
        ni += 1
        every = visible == m
        while True:
            c = 2.0
            found = False
            for g in range(m):
                if present[g] and head[g] < end[g]:
                    value = frac[head[g]]
                    if not found or value < c:
                        c, found = value, True
            if not found:
                break
            for g in range(m):
                if present[g] and head[g] < end[g] and frac[head[g]] == c:
                    head[g] += 1
                    hbase[g] += 1
            visible = 0
            for g in range(m):
                if not present[g] or not hidden[hbase[g]]:
                    visible += 1
            if visible != out_visible[ni-1]:
                out_frac[nc] = c
                nc += 1
                out_visible[ni] = visible
                ni += 1
                if visible != m:
                    every = False
        if every:
            nc, ni = c0, i0
            continue
        out_keys[nk] = k
        nk += 1
        out_start[nk] = nc
    counts[0], counts[1], counts[2] = nk, nc, ni


def _merge_numpy(m, keys, key_off, start, start_off, frac, frac_off, hidden, hid_off,
                 p, present, head, end, hbase, out_keys, out_start, out_frac, out_visible, counts):
    keys = np.asarray(keys, dtype=np.int64)
    start = np.asarray(start, dtype=np.int64)
    frac = np.asarray(frac, dtype=np.float64)
    hidden = np.asarray(hidden, dtype=bool)
    out_start[0] = 0
    union = np.unique(keys)
    if not len(union):
        counts[:] = 0
        return
    frames, cut_edge, cut_frac = [], [], []
    for g in range(m):
        kg = keys[key_off[g]:key_off[g+1]]
        sg = start[start_off[g]:start_off[g+1]]
        fg = frac[frac_off[g]:frac_off[g+1]]
        hg = hidden[hid_off[g]:hid_off[g+1]]
        frames.append((kg, sg, fg, hg))
        if not len(kg):
            continue
        n = np.diff(sg)
        if n.size:
            ends = np.cumsum(np.r_[0, n])
            local = np.arange(ends[-1])-np.repeat(ends[:-1], n)
            cut_edge.append(np.repeat(np.searchsorted(union, kg), n))
            cut_frac.append(fg[np.repeat(sg[:-1], n)+local])
    if cut_edge:
        edge, fval = np.concatenate(cut_edge), np.concatenate(cut_frac)
        order = np.lexsort((fval, edge))
        edge, fval = edge[order], fval[order]
        keep = np.ones(len(edge), dtype=bool)
        keep[1:] = (edge[1:] != edge[:-1]) | (fval[1:] != fval[:-1])
        cut_edge, cut_frac = edge[keep], fval[keep]
    else:
        cut_edge = np.empty(0, dtype=np.int64)
        cut_frac = np.empty(0, dtype=np.float64)
    edges = np.arange(len(union))
    lo = np.searchsorted(cut_edge, edges)
    hi = np.searchsorted(cut_edge, edges, side='right')
    nk = nc = ni = 0
    for e, k in enumerate(union):
        mc = cut_frac[lo[e]:hi[e]]
        visible = np.zeros(len(mc)+1, dtype=np.int64)
        for g in range(m):
            kg, sg, fg, hg = frames[g]
            q = np.searchsorted(kg, k)
            if q >= len(kg) or kg[q] != k:
                visible += 1
                continue
            n = sg[q+1]-sg[q]
            if n:
                f = fg[sg[q]:sg[q+1]]
                idx = np.searchsorted(f, mc)
                cum = np.cumsum((idx < n) & (f[np.minimum(idx, n-1)] == mc), dtype=np.int64)
            else:
                cum = np.empty(0, dtype=np.int64)
            base = sg[q]+q
            visible += ~hg[base:base+n+1][np.r_[0, cum]]
        if np.all(visible == m):
            continue
        out_keys[nk] = k
        nk += 1
        change = np.nonzero(visible[1:] != visible[:-1])[0]
        out_visible[ni] = visible[0]
        ni += 1
        if len(change):
            out_frac[nc:nc+len(change)] = mc[change]
            nc += len(change)
            out_visible[ni:ni+len(change)] = visible[change+1]
            ni += len(change)
        out_start[nk] = nc
    counts[0], counts[1], counts[2] = nk, nc, ni


def _fade_frames(frames):
    m = len(frames)
    if not 1 <= m <= MAX_SPLITS:
        raise ValueError('fade_splits accepts one to four frames')
    for f in frames:
        if not isinstance(f, Splits):
            raise TypeError('fade_splits accepts Splits only')
    keys, starts, fracs, hides = [], [], [], []
    key_off = np.zeros(m+1, dtype=np.int64)
    start_off = np.zeros(m+1, dtype=np.int64)
    frac_off = np.zeros(m+1, dtype=np.int64)
    hid_off = np.zeros(m+1, dtype=np.int64)
    for i, f in enumerate(frames):
        k = np.asarray(f.keys, dtype=np.int64).ravel()
        s = np.asarray(f.start, dtype=np.int64).ravel()
        x = np.asarray(f.fractions, dtype=np.float64).ravel()
        h = np.asarray(f.hidden, dtype=bool).ravel()
        if len(k):
            if len(s) != len(k)+1 or len(h) != len(x)+len(k):
                raise ValueError('invalid Splits layout')
        else:
            if not len(s):
                s = np.zeros(1, dtype=np.int64)
        keys.append(k)
        starts.append(s)
        fracs.append(x)
        hides.append(h)
        key_off[i+1] = key_off[i]+len(k)
        start_off[i+1] = start_off[i]+len(s)
        frac_off[i+1] = frac_off[i]+len(x)
        hid_off[i+1] = hid_off[i]+len(h)
    keys = np.concatenate(keys)
    starts = np.concatenate(starts)
    fracs = np.concatenate(fracs)
    hides = np.concatenate(hides)
    out_keys = np.empty(len(keys), dtype=np.int64)
    out_start = np.empty(len(keys)+1, dtype=np.int64)
    out_frac = np.empty(len(fracs), dtype=np.float64)
    out_visible = np.empty(len(keys)+len(fracs), dtype=np.int64)
    counts = np.empty(3, dtype=np.int64)
    scratch = (np.zeros(m, dtype=np.int64), np.zeros(m, dtype=bool),
               np.zeros(m, dtype=np.int64), np.zeros(m, dtype=np.int64),
               np.zeros(m, dtype=np.int64))
    with _condition:
        kernel = _merge_kernel
    arguments = (m, keys, key_off, starts, start_off, fracs, frac_off, hides, hid_off,
                 *scratch, out_keys, out_start, out_frac, out_visible, counts)
    if kernel is not None:
        kernel(*arguments)
    else:
        _merge_numpy(*arguments)
    nk, nc, ni = int(counts[0]), int(counts[1]), int(counts[2])
    weights = out_visible[:ni].astype(np.float64)/m
    result = (out_keys[:nk].copy(), out_start[:nk+1].copy(), out_frac[:nc].copy(),
              weights == 0, weights)
    for a in result:
        a.flags.writeable = False
    return WeightedSplits(result[0], result[1], result[2], result[3], frames[-1].grid, result[4])


def fade_splits(frames):
    """Merge one to four Splits into time-weighted hidden intervals."""
    frames = tuple(frames)
    if not frames:
        raise ValueError('fade_splits needs at least one frame')
    return _fade_frames(frames)


def expand_weighted(route, splits, base):
    """Insert shared split vertices and return hidden travel steps with weights."""
    route = np.asarray(route, dtype=np.int64)
    steps = max(0, len(route)-1)
    if not len(splits.keys) or not steps:
        return route, np.zeros(steps, dtype=bool), np.ones(steps)
    a, b = route[:-1], route[1:]
    key = _keys(a, b)
    s = np.minimum(np.searchsorted(splits.keys, key), len(splits.keys)-1)
    found = splits.keys[s] == key
    n = np.where(found, np.diff(splits.start)[s], 0)
    offsets = np.r_[0, np.cumsum(n+1)]
    step = np.repeat(np.arange(steps), n+1)
    local = np.arange(offsets[-1])-offsets[step]
    forward = a[step] < b[step]
    q = splits.start[s[step]]+np.where(forward, local-1, n[step]-local)
    result = np.empty(offsets[-1]+1, dtype=np.int64)
    result[:-1] = np.where(local == 0, a[step], base+q)
    result[-1] = route[-1]
    interval = splits.start[s[step]]+s[step]+np.where(forward, local, n[step]-local)
    weights = np.where(found[step], splits.weights[interval], 1.)
    return result, weights == 0, weights
