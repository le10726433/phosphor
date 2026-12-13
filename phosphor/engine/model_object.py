"""Imported 3D wireframes: OBJ parsing, feature-edge reduction and bounded routing."""
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
import base64
import heapq
import math
import zlib
from pathlib import Path
import numpy as np

MODEL_OBJECT = '3D model'
# Safety limit only (0.38.0-dev). Every kept feature edge is drawn; a pass at 60 Hz has about 800
# samples, so dense models trace dimly and coarsely unless Path Trace shows part of them.
MAX_MODEL_EDGES = 32768
MAX_MODEL_VERTICES = 2*MAX_MODEL_EDGES
MAX_MODEL_CLIPS = 10
OCCLUDER_MAX_TRIANGLES = 10_000
OCCLUDER_MAX_VERTICES = 3*OCCLUDER_MAX_TRIANGLES
OCCLUDER_BOUND = 64.
# 0.59.0-dev: raised from 64 MB / 200,000 faces so dense scans reach the importer's
# simplifier; models over SUGGESTED_TRIANGLES open with Simplify pre-ticked.
MAX_OBJ_BYTES = 512*1024*1024
MAX_OBJ_FACES = 2_000_000
MAX_MODEL_BYTES = MAX_OBJ_BYTES
MAX_MODEL_FACES = MAX_OBJ_FACES
CREASE_DEGREES = 30.
MIN_FEATURE_EDGES = 12  # Fewer sharp edges than this means a smooth model.
WELD_FRACTION = 1e-6  # Of the model's bounding-box diagonal.


@dataclass(frozen=True)
class Model:
    name: str = 'Model'
    vertices: tuple = ()  # (x, y, z), centred and scaled to unit radius
    edges: tuple = ()  # (a, b) vertex indices, a < b
    animation: object = None
    clips: tuple = ()
    occluder_vertices: bytes = b''
    occluder_triangles: bytes = b''

    @staticmethod
    def encode_occluder(points, faces):
        return (zlib.compress(np.ascontiguousarray(points, dtype='<f4').tobytes(), 9),
                zlib.compress(np.ascontiguousarray(faces, dtype='<u4').tobytes(), 9))

    @property
    def has_occluder(self):
        return bool(self.occluder_triangles)

    @staticmethod
    def _occluder_array(data, limit, dtype, decoded):
        if not data: return np.frombuffer(b'', dtype=decoded).reshape(0, 3)
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(data, limit + 1)
            if len(raw) > limit or len(raw) % 12 or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ValueError('Invalid model surface size.')
            values = np.frombuffer(raw, dtype=dtype).astype(decoded)
            return np.frombuffer(values.tobytes(), dtype=decoded).reshape(-1, 3)
        except (zlib.error, TypeError) as error:
            raise ValueError('Invalid compressed model surface.') from error

    @cached_property
    def occluder_points(self):
        return self._occluder_array(self.occluder_vertices, OCCLUDER_MAX_VERTICES*12, '<f4', '<f8')

    @cached_property
    def occluder_faces(self):
        return self._occluder_array(self.occluder_triangles, OCCLUDER_MAX_TRIANGLES*12, '<u4', '<i8')

    def __post_init__(self):
        if self.animation is not None and self.clips == (self.animation,):
            object.__setattr__(self, 'clips', ())

    def all_clips(self):
        """Return every embedded clip, including the legacy active clip."""
        return self.clips or ((self.animation,) if self.animation is not None else ())

    def active_index(self):
        """Find the active clip, preferring identity over value equality."""
        if self.animation is None: return None
        clips = self.all_clips()
        for i, clip in enumerate(clips):
            if clip is self.animation: return i
        for i, clip in enumerate(clips):
            if clip == self.animation: return i
        return None

    def with_active(self, index):
        """Select an embedded clip or keep all clips in a static model."""
        return replace(self, clips=self.all_clips(), animation=None if index is None else self.all_clips()[index])

    # 0.55.0-dev: lru lookups (scene_plan, planned_route, model_route) hash the model on
    # every frame and audio block. Frozen fields never change, so the field hash is
    # computed once per instance. Equality is still the dataclass field comparison.
    def __hash__(self):
        value = self.__dict__.get('_hash')
        if value is None:
            fields = (self.name, self.vertices, self.edges)
            fields = fields if self.animation is None else (*fields, self.animation)
            # The active index too: two equal clips in one model are still different choices.
            if self.clips: fields = (*fields, self.clips, self.active_index())
            if self.occluder_vertices or self.occluder_triangles:
                fields = (*fields, self.occluder_vertices, self.occluder_triangles)
            value = hash(fields)
            object.__setattr__(self, '_hash', value)
        return value

    def __eq__(self, other):
        """Field equality, identity-fast after the first compare (P7c, hot spot H2).

        A cache that holds an equal model from an earlier load (reopening a scene, loading the
        model again) compared every vertex and edge on each lookup: 0.74 ms at 18,796 edges.
        Models found equal share a key object, so later compares are one identity test. The
        key only joins models proven equal, so equality itself is unchanged.
        """
        if self is other: return True
        if other.__class__ is not self.__class__: return NotImplemented
        mine, theirs = self.__dict__.get('_same'), other.__dict__.get('_same')
        if mine is not None and mine is theirs: return True
        hashes = self.__dict__.get('_hash'), other.__dict__.get('_hash')
        if None not in hashes and hashes[0] != hashes[1]: return False  # Cached hashes of the same fields.
        if (self.name, self.vertices, self.edges, self.animation, self.clips, self.occluder_vertices, self.occluder_triangles) != (other.name, other.vertices, other.edges, other.animation, other.clips, other.occluder_vertices, other.occluder_triangles):
            return False
        if self.clips and self.active_index() != other.active_index():
            return False
        key = mine or theirs or object()
        object.__setattr__(self, '_same', key); object.__setattr__(other, '_same', key)
        return True

    def __reduce__(self):
        # Never carry the caches across pickling: string hashes differ per process.
        fields = (self.name, self.vertices, self.edges)
        if self.occluder_vertices or self.occluder_triangles:
            return type(self), (*fields, self.animation, self.clips, self.occluder_vertices, self.occluder_triangles)
        if self.clips: return type(self), (*fields, self.animation, self.clips)
        return type(self), fields if self.animation is None else (*fields, self.animation)

    def document(self):
        value = dict(name=self.name, vertices=[list(v) for v in self.vertices], edges=[list(e) for e in self.edges])
        if self.clips:
            value.update(animations=[clip.document() for clip in self.clips], active=self.active_index())
        elif self.animation is not None: value['animation'] = self.animation.document()
        if self.occluder_vertices or self.occluder_triangles:
            value.update(occluder_vertices=base64.b64encode(self.occluder_vertices).decode('ascii'),
                         occluder_triangles=base64.b64encode(self.occluder_triangles).decode('ascii'))
        return value

    @classmethod
    def read(cls, value):
        surfaces = {'occluder_vertices', 'occluder_triangles'}
        if (not isinstance(value, dict) or set(value) & surfaces not in (set(), surfaces)
                or set(value) - surfaces not in ({'name', 'vertices', 'edges'}, {'name', 'vertices', 'edges', 'animation'}, {'name', 'vertices', 'edges', 'animations', 'active'})):
            raise ValueError('Unsupported 3D model data.')
        if not isinstance(value['vertices'], list) or not isinstance(value['edges'], list):
            raise ValueError('Unsupported 3D model data.')
        from phosphor.engine.model_animation import ModelAnimation
        animation = ModelAnimation.read(value['animation']) if 'animation' in value else None
        clips = ()
        if 'animations' in value:
            items, active = value['animations'], value['active']
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_MODEL_CLIPS:
                raise ValueError('Invalid model animation choices.')
            if active is not None and (type(active) is not int or not 0 <= active < len(items)):
                raise ValueError('Invalid active model animation.')
            clips = tuple(ModelAnimation.read(item) for item in items)
            animation = None if active is None else clips[active]
        payloads = []
        for key, limit in (('occluder_vertices', OCCLUDER_MAX_VERTICES), ('occluder_triangles', OCCLUDER_MAX_TRIANGLES)):
            text = value.get(key, '')
            if not isinstance(text, str) or len(text) > (limit*12 + 1024)*4//3 + 4:
                raise ValueError('Invalid model surface encoding.')
            try: payloads.append(base64.b64decode(text, validate=True))
            except ValueError as error: raise ValueError('Invalid model surface encoding.') from error
        result = cls(value['name'], tuple(tuple(v) for v in value['vertices']), tuple(tuple(e) for e in value['edges']), animation, clips, *payloads)
        # Surfaces anywhere (the model's or a clip's) are checked together, so a clip occluder
        # without the model's own surfaces is refused here, active or parked.
        if surfaces & set(value) or any(clip.occluder is not None for clip in result.all_clips()): result.validate()
        return result

    def validate(self):
        """Raise ValueError for bad data. A model that passed once is not checked again:
        signal_engine.validate runs on every render (each frame and audio block)."""
        if self.__dict__.get('_valid'):
            return
        self._check()
        object.__setattr__(self, '_valid', True)

    def _check(self):
        if type(self.occluder_vertices) is not bytes or type(self.occluder_triangles) is not bytes or bool(self.occluder_vertices) != bool(self.occluder_triangles):
            raise ValueError('Invalid model surfaces.')
        if self.has_occluder:
            points, faces = self.occluder_points, self.occluder_faces
            if (not 3 <= len(points) <= OCCLUDER_MAX_VERTICES or not 1 <= len(faces) <= OCCLUDER_MAX_TRIANGLES
                    or not np.isfinite(points).all() or np.any(np.abs(points) > OCCLUDER_BOUND)
                    or np.any(faces >= len(points)) or np.any(faces[:, 0] == faces[:, 1])
                    or np.any(faces[:, 0] == faces[:, 2]) or np.any(faces[:, 1] == faces[:, 2])):
                raise ValueError('Invalid model surfaces.')
        if len(self.all_clips()) > MAX_MODEL_CLIPS or (self.clips and self.animation is not None and self.active_index() is None):
            raise ValueError('Invalid model animation choices.')
        for clip in self.all_clips():
            clip.validate()
            if (self.has_occluder != (clip.occluder is not None)
                    or self.has_occluder and clip.occluder.vertex_count != len(self.occluder_points)):
                raise ValueError('Model surfaces do not match the model.')
            if clip.vertex_count != len(self.vertices):
                raise ValueError('Animation vertices do not match the model.')
        if not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 64:
            raise ValueError('A 3D model needs a name of 1-64 characters.')
        if not 1 <= len(self.edges) <= MAX_MODEL_EDGES or not 2 <= len(self.vertices) <= MAX_MODEL_VERTICES:
            raise ValueError(f'A 3D model needs 1-{MAX_MODEL_EDGES} edges and at most {MAX_MODEL_VERTICES} vertices.')
        for vertex in self.vertices:
            if len(vertex) != 3 or any(type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 1.001 for x in vertex):
                raise ValueError('3D model vertices must be finite and normalized.')
        seen = set()
        for edge in self.edges:
            if len(edge) != 2 or any(type(i) is not int or not 0 <= i < len(self.vertices) for i in edge) or edge[0] >= edge[1] or edge in seen:
                raise ValueError('Invalid 3D model edge.')
            seen.add(edge)


@dataclass(frozen=True)
class ImportReport:
    source_edges: int
    kept_edges: int
    limited: bool  # More feature edges existed than the budget allows.
    smooth: bool  # Too few sharp edges; the sharpest available were kept instead.
    simplified: bool = False
    source_triangles: int = 0
    result_triangles: int = 0
    boundary_collapses: int = 0  # Open-edge vertices removed to reach the target.
    handles_closed: int = 0  # Holes/handles closed to reach the target (about).
    topology_changed: bool = False
    floor_triangles: int = 0  # Lowest count reachable without changing the outline/topology.
    occluder_triangles: int = 0
    occluder_source_triangles: int = 0
    occluder_note: str = ''


def _index(token, count, line):
    try:
        value = int(token.split('/')[0])
    except ValueError as error:
        raise ValueError(f'Invalid OBJ element on line {line}.') from error
    index = value-1 if value > 0 else count+value
    if value == 0 or not 0 <= index < count:
        raise ValueError(f'OBJ line {line} refers to a missing vertex.')
    return index


def parse_obj(text):
    """Vertices, polygon faces and explicit polylines. Unused OBJ statements are ignored."""
    vertices, faces, lines = [], [], []
    for number, raw in enumerate(text.splitlines(), 1):
        parts = raw.split('#', 1)[0].split()
        if not parts:
            continue
        kind = parts[0]
        if kind == 'v':
            try:
                vertex = tuple(float(x) for x in parts[1:4])
            except ValueError as error:
                raise ValueError(f'Invalid OBJ vertex on line {number}.') from error
            if len(vertex) != 3 or not all(math.isfinite(x) for x in vertex):
                raise ValueError(f'Invalid OBJ vertex on line {number}.')
            vertices.append(vertex)
        elif kind == 'f' and len(parts) >= 4:
            faces.append([_index(token, len(vertices), number) for token in parts[1:]])
            if len(faces) > MAX_OBJ_FACES:
                raise ValueError(f'This OBJ has more than {MAX_OBJ_FACES} faces. Simplify it first.')
        elif kind == 'l' and len(parts) >= 3:
            lines.append([_index(token, len(vertices), number) for token in parts[1:]])
    if not vertices or not (faces or lines):
        raise ValueError('This OBJ has no faces or lines to draw.')
    return vertices, faces, lines


def _weld(vertices, label='OBJ'):
    points = np.asarray(vertices, dtype=float)
    span = float(np.linalg.norm(points.max(axis=0)-points.min(axis=0)))
    if span <= 0:
        raise ValueError(f'This {label} has no size: every vertex is in the same place.')
    _, first, inverse = np.unique(np.rint(points/(span*WELD_FRACTION)).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    return points[first], inverse.ravel()


def _face_normal(polygon, points):
    """Newell's method, which also handles non-planar and concave polygons."""
    x = y = z = 0.
    for a, b in zip(polygon, polygon[1:]+polygon[:1]):
        (ax, ay, az), (bx, by, bz) = points[a], points[b]
        x += (ay-by)*(az+bz)
        y += (az-bz)*(ax+bx)
        z += (ax-bx)*(ay+by)
    length = math.sqrt(x*x+y*y+z*z)
    return (x/length, y/length, z/length) if length > 1e-30 else None


def _edge_scores(points, faces, lines, welded):
    """Sharpness of every unique edge: 180 for an open or explicit edge, else the crease angle."""
    normals = {}
    pts = points.tolist()
    for face in faces:
        polygon = []
        for vertex in face:
            vertex = int(welded[vertex])
            if not polygon or polygon[-1] != vertex:
                polygon.append(vertex)
        if len(polygon) > 1 and polygon[0] == polygon[-1]:
            polygon.pop()
        if len(polygon) < 3:
            continue
        normal = _face_normal(polygon, pts)
        if normal is None:
            continue
        for a, b in zip(polygon, polygon[1:]+polygon[:1]):
            if a != b:
                normals.setdefault((min(a, b), max(a, b)), []).append(normal)
    scores = {}
    for edge, found in normals.items():
        if len(found) != 2:
            scores[edge] = 180.
        else:
            # Absolute dot product: exported meshes often have inconsistent winding.
            dot = min(1., abs(found[0][0]*found[1][0]+found[0][1]*found[1][1]+found[0][2]*found[1][2]))
            scores[edge] = math.degrees(math.acos(dot))
    for line in lines:
        for a, b in zip(line, line[1:]):
            a, b = int(welded[a]), int(welded[b])
            if a != b:
                scores[(min(a, b), max(a, b))] = 180.
    return scores


def reduce_edges(scores):
    """Keep the edges that define the form, within the sample budget."""
    ranked = sorted(scores, key=lambda edge: (-scores[edge], edge))
    sharp = [edge for edge in ranked if scores[edge] >= CREASE_DEGREES]
    smooth = len(sharp) < min(MIN_FEATURE_EDGES, len(ranked))
    chosen = ranked if smooth else sharp
    return chosen[:MAX_MODEL_EDGES], len(chosen) > MAX_MODEL_EDGES, smooth


def _triangles(faces, welded):
    if isinstance(faces, np.ndarray) and faces.ndim == 2 and faces.shape[1] == 3 and np.issubdtype(faces.dtype, np.integer):
        tris = welded[faces]
        return tris[(tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) &
                    (tris[:, 0] != tris[:, 2])].astype(np.int64)
    result = []
    for face in faces:
        polygon = []
        for vertex in face:
            vertex = int(welded[vertex])
            if not polygon or polygon[-1] != vertex:
                polygon.append(vertex)
        if len(polygon) > 1 and polygon[0] == polygon[-1]:
            polygon.pop()
        for i in range(1, len(polygon)-1):
            a, b, c = polygon[0], polygon[i], polygon[i+1]
            if a != b and b != c and a != c:
                result.append((a, b, c))
    return np.asarray(result, dtype=np.int64).reshape(-1, 3)


def source_triangle_count(vertices, faces, label='OBJ'):
    _, welded = _weld(vertices, label)
    return len(_triangles(faces, welded))


def model_from_obj(text, name='Model', simplify_to=None):
    return model_from_mesh(*parse_obj(text), name, 'OBJ', simplify_to)


def model_from_mesh(vertices, faces, lines, name='Model', label='OBJ', simplify_to=None, progress=None, vertex_indices=None, occluder_indices=None):
    """progress: optional mesh_simplify.Progress, updated with the stage as this runs."""
    def stage(text):
        if progress is not None:
            progress.stage, progress.state = text, None
    if simplify_to is not None:
        from phosphor.engine import mesh_simplify
        stage('Welding vertices…')
        points, welded = _weld(vertices, label)
        tris = _triangles(faces, welded)
        locked = np.zeros(len(points), dtype=bool)
        for line in lines:
            locked[welded[np.asarray(line, dtype=np.int64)]] = True
        stage('Simplifying…')
        result = mesh_simplify.simplify(points, tris, simplify_to, locked, relax=True,
                                        progress=progress)
        stage('Finding feature edges…')
        rep = np.full(len(points), -1, dtype=np.int64)
        rep[welded[::-1]] = np.arange(len(welded))[::-1]
        faces = rep[result.kept_vertex_indices[result.faces]].tolist()
        model, report = _model_from_mesh(vertices, faces, lines, name, label, vertex_indices, occluder_indices)
        return model, ImportReport(report.source_edges, report.kept_edges, report.limited,
                                   report.smooth, True, result.source_triangles,
                                   result.result_triangles, result.boundary_collapses,
                                   result.handles_closed, result.topology_changed,
                                   result.floor_triangles, report.occluder_triangles,
                                   report.occluder_source_triangles, report.occluder_note)
    stage('Finding feature edges…')
    return _model_from_mesh(vertices, faces, lines, name, label, vertex_indices, occluder_indices)


def _model_from_mesh(vertices, faces, lines, name, label, vertex_indices=None, occluder_indices=None):
    if isinstance(faces, np.ndarray):
        faces = faces.tolist()
    if isinstance(lines, np.ndarray):
        lines = lines.tolist()
    points, welded = _weld(vertices, label)
    scores = _edge_scores(points, faces, lines, welded)
    if not scores:
        raise ValueError(f'This {label} has no usable edges.')
    kept, limited, smooth = reduce_edges(scores)
    used = sorted({vertex for edge in kept for vertex in edge})
    if vertex_indices is not None or occluder_indices is not None:
        rep = np.full(len(points), -1, dtype=np.int64)
        rep[welded[::-1]] = np.arange(len(welded))[::-1]
    if vertex_indices is not None:
        vertex_indices.extend(rep[used].tolist())
    index = {vertex: position for position, vertex in enumerate(used)}
    local = points[used]
    centre = (local.min(axis=0)+local.max(axis=0))/2
    local = local-centre
    radius = float(np.linalg.norm(local, axis=1).max())
    if radius <= 0:
        raise ValueError(f'This {label} has no size after reduction.')
    local = local/radius
    edges = tuple(sorted((index[a], index[b]) for a, b in kept))
    model = Model((name.strip() or 'Model')[:64], tuple(tuple(float(x) for x in point) for point in local), edges)
    tris = _triangles(faces, welded)
    source_count = len(tris)
    note = '' if source_count else 'lines'
    if source_count:
        occ_used = np.unique(tris)
        if source_count > OCCLUDER_MAX_TRIANGLES:
            from phosphor.engine import mesh_simplify
            result = mesh_simplify.simplify(points, tris, OCCLUDER_MAX_TRIANGLES, relax=True)
            occ_used, tris = result.kept_vertex_indices, result.faces
            note = 'simplified'
        else:
            tris = np.searchsorted(occ_used, tris)
        occ_points = (points[occ_used]-centre)/radius
        if np.any(np.abs(occ_points) > OCCLUDER_BOUND):
            note = 'bounds'
        elif len(tris) > OCCLUDER_MAX_TRIANGLES or len(occ_points) > OCCLUDER_MAX_VERTICES:
            note = 'size'  # The simplifier could not reach the cap (e.g. thousands of loose triangles).
        else:
            occ_vertices, occ_triangles = Model.encode_occluder(occ_points, tris)
            model = replace(model, occluder_vertices=occ_vertices, occluder_triangles=occ_triangles)
            if occluder_indices is not None: occluder_indices.extend(rep[occ_used].tolist())
    model.validate()
    return model, ImportReport(len(scores), len(edges), limited, smooth,
                               occluder_triangles=len(tris) if model.has_occluder else 0,
                               occluder_source_triangles=source_count, occluder_note=note)


def load_obj(path, simplify_to=None):
    path = Path(path)
    if path.stat().st_size > MAX_OBJ_BYTES:
        raise ValueError(f'OBJ files are limited to {MAX_OBJ_BYTES//(1024*1024)} MB.')
    return model_from_obj(path.read_text(encoding='utf-8', errors='replace'), path.stem, simplify_to)


def _connect_components(points, edges):
    """Straight connector edges joining separate parts by their nearest vertices."""
    parent = list(range(len(points)))
    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in edges:
        parent[root(a)] = root(b)
    # Each step joins the part holding vertex 0 to its nearest other part. Before
    # 0.55.0-dev every step rebuilt the full connected × remaining distance matrix
    # (O(parts × V²)); now each remaining vertex keeps its nearest connected vertex and
    # only the newly joined part's distances are computed. The result is identical: the
    # same norms, and ties go to the lowest connected index, then the lowest remaining
    # index, exactly as argmin over the row-major matrix did.
    labels = np.array([root(i) for i in range(len(points))])
    remaining = np.flatnonzero(labels != labels[0])
    joined = np.flatnonzero(labels == labels[0])
    best = np.full(len(remaining), np.inf)
    nearest = np.zeros(len(remaining), dtype=np.int64)
    connectors = []
    while len(remaining):
        for start in range(0, len(joined), 256):  # Bounded memory for large parts.
            rows = joined[start:start+256]
            distances = np.linalg.norm(points[rows, None]-points[None, remaining], axis=2)
            low = np.argmin(distances, axis=0)  # First (lowest) joined index per column.
            value = distances[low, np.arange(len(remaining))]
            # A part joined later may hold lower indices: an equal distance then wins.
            better = (value < best) | ((value == best) & (rows[low] < nearest))
            best[better], nearest[better] = value[better], rows[low[better]]
        minimum = best.min()
        ties = np.flatnonzero(best == minimum)
        j = ties[np.lexsort((remaining[ties], nearest[ties]))[0]]
        a, b = int(nearest[j]), int(remaining[j])
        connectors.append((min(a, b), max(a, b)))
        moved = labels[remaining] == labels[b]
        joined = remaining[moved]  # Ascending, like remaining.
        remaining, best, nearest = remaining[~moved], best[~moved], nearest[~moved]
    return connectors


def _retraced_edges(points, edges):
    """Extra passes that pair odd vertices along short paths, so a closed route exists."""
    adjacency = [[] for _ in points]
    for a, b in edges:
        length = float(np.linalg.norm(points[a]-points[b]))
        adjacency[a].append((b, length))
        adjacency[b].append((a, length))
    odd = sorted(i for i, links in enumerate(adjacency) if len(links) % 2)
    extra = []
    while odd:
        start = odd.pop(0)
        targets, pending, best, previous = set(odd), [(0., start)], {start: 0.}, {}
        end = None
        while pending:
            distance, vertex = heapq.heappop(pending)
            if distance > best[vertex]:
                continue
            if vertex in targets:
                end = vertex
                break
            for neighbor, length in adjacency[vertex]:
                candidate = distance+length
                if candidate < best.get(neighbor, float('inf')):
                    best[neighbor], previous[neighbor] = candidate, vertex
                    heapq.heappush(pending, (candidate, neighbor))
        odd.remove(end)
        while end != start:
            extra.append((previous[end], end))
            end = previous[end]
    return extra


@lru_cache(maxsize=64)
def model_route(model):
    """Vertices, edges including connectors, closed route, and the connector edges."""
    points = np.array(model.vertices, dtype=float)
    points.setflags(write=False)
    edges = list(model.edges)
    connectors = _connect_components(points, edges)
    edges += connectors
    adjacency = [[] for _ in points]
    for index, (a, b) in enumerate(edges+_retraced_edges(points, edges)):
        adjacency[a].append((b, index))
        adjacency[b].append((a, index))
    used, stack, route = set(), [0], []
    while stack:
        vertex = stack[-1]
        while adjacency[vertex] and adjacency[vertex][-1][1] in used:
            adjacency[vertex].pop()
        if adjacency[vertex]:
            neighbor, index = adjacency[vertex].pop()
            used.add(index)
            stack.append(neighbor)
        else:
            route.append(stack.pop())
    route = np.array(route[::-1])
    route.setflags(write=False)
    joined = np.array(connectors, dtype=int).reshape(-1, 2)
    joined.setflags(write=False)
    return points, edges, route, joined
