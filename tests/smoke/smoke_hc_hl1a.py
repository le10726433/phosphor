"""Hand checks for wave 31 (HL1a hidden lines), beyond smoke_hidden_lines.

hl1a-01 the row: Hide drops a tilted cube's three back edges, the visible edges get the freed time, Undo/Redo, no row
for a Tilting circle or Text, no sideways scroll;
hl1a-02 a spinning hidden Cube at 110 Hz: edges hide as they turn away, nothing lingers, every Travel mode hides;
hl1a-03 imported models: the dialog's Surfaces line, a concave mug with a handle hides its inner lines, an old scene's
greyed row, a lines-only OBJ, a video trace;
hl1a-04 a dense model (12,800 triangles): the simplified surface's wrongly hidden edges against the full surface; an
animated glTF hides as it moves; playing both with Hide: underruns;
hl1a-05 Perspective then Spin, the Approximate note (Fourier, Subdivide + Twist, Wobble), Gridify copies (they hide
each other where they overlap on screen: the user's decision of December 2, 2026), Path
Start/Trace;
hl1a-06 the cycle inspector: hidden runs dotted, no share;
hl1a-07 save and reopen a scene and a project; copy and paste the clip.

The reference is independent of the occlusion kernel: every drawn edge is sampled densely in its posed 3D frame and
each point is ray-cast toward the viewer against the object's own posed surface triangles (exact for convex and concave
meshes; Perspective uses the same reciprocal depth as the Perspective step, under which planes stay planes). The
engine is judged on what the audio draws: the plan's drawn route segments and one cycle of beam samples
(cycle_inspection, the audio's own _beam).
"""
import _path  # noqa: F401
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, on_primary_screen, wait
from phosphor.editor import cycle_inspector as ci_view
from phosphor.editor import qt_app as q
from phosphor.editor.model_import_dialog import ModelImportDialog
from phosphor.engine import hidden_lines, model_object, occlusion
from phosphor.engine import signal_engine as se
from phosphor.engine.composition import COMPOSER, SANDBOX, Clip, Note, Project
from phosphor.engine.cycle_inspection import inspect_cycle
from phosphor.engine.mesh_formats import read_mesh, source_triangles
from phosphor.engine.model_object import MODEL_OBJECT
from phosphor.engine.scene_path import TRAVEL_MODES
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.transforms import NoiseOptions, Param, new_transform
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT
from phosphor.storage import app_files as af
from tests.fixtures.dense_mesh import animated_dense_model, dense_mesh_obj
from tests.unit.scene_versions import downgrade

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
RATE = 48000
q.configure_graphics()
app = QApplication([])


def step(kind, **params):
    result = new_transform(kind)
    for name, value in params.items(): result = result.with_param(name, Param(value))
    return result


# The independent reference ---------------------------------------------------------------------------------------
def posed(shape, seconds, tempo=120., geometry=None):
    """Posed wireframe (V, 3), its edges, the posed surface (O, 3), its faces and the Perspective camera (or None).
    geometry: (wireframe, edges, surface points, faces) in object space, posed with `shape` (its own steps, if any)."""
    if geometry is None:
        raw, edges, _ = se.shape_geometry(shape)
        occ, faces = hidden_lines.occluder_at(shape, seconds, tempo)
    else:
        raw, edges, occ, faces = geometry
    v = se.posed_object(seconds, shape, raw, include_depth=True, tempo=tempo)[0] * shape.shape_size
    o = se.posed_object(seconds, shape, occ, include_depth=True, animate=False, tempo=tempo)[0] * shape.shape_size
    camera = se.perspective_camera(shape, shape.transforms, seconds, tempo, {}, (), (0, 0))
    return np.asarray(v, float), np.asarray(edges, int), np.asarray(o, float), np.asarray(faces, int), camera


def ray_hidden(points, occ, faces, camera, tolerance):
    """True where a surface triangle covers the point and lies nearer the viewer by more than `tolerance`."""
    keys = occlusion.depth_keys(points[:, 2], camera)
    tri = occ[faces]
    tri_keys = occlusion.depth_keys(tri[..., 2].reshape(-1), camera).reshape(len(faces), 3)
    a = tri[:, 0, :2]; v0 = tri[:, 1, :2] - a; v1 = tri[:, 2, :2] - a
    d00 = (v0 * v0).sum(1); d01 = (v0 * v1).sum(1); d11 = (v1 * v1).sum(1)
    denom = d00 * d11 - d01 * d01
    usable = np.abs(denom) > 1e-14 * np.maximum(d00 * d11, 1e-30)
    a, v0, v1, d00, d01, d11, denom, tri_keys = (x[usable] for x in (a, v0, v1, d00, d01, d11, denom, tri_keys))
    hidden = np.zeros(len(points), bool)
    for start in range(0, len(points), 512):
        p = points[start:start + 512, :2][:, None, :] - a[None]
        d20 = (p * v0[None]).sum(2); d21 = (p * v1[None]).sum(2)
        bv = (d11 * d20 - d01 * d21) / denom; bw = (d00 * d21 - d01 * d20) / denom; bu = 1 - bv - bw
        inside = (bu >= -1e-9) & (bv >= -1e-9) & (bw >= -1e-9)
        depth = bu * tri_keys[None, :, 0] + bv * tri_keys[None, :, 1] + bw * tri_keys[None, :, 2]
        hidden[start:start + 512] = np.any(inside & (depth > keys[start:start + 512, None] + tolerance), axis=1)
    return hidden


def reference(shape, seconds, tempo=120., geometry=None):
    """Dense samples of every drawn edge: 2D position, hidden by the ray cast, ambiguous (near a change), edge id."""
    v, edges, occ, faces, camera = posed(shape, seconds, tempo, geometry)
    span = float(np.ptp(v[:, :2], axis=0).max())
    keys = occlusion.depth_keys(np.r_[v[:, 2], occ[:, 2]], camera)
    tolerance = 1e-4 * float(np.ptp(keys)) + 1e-12
    # The kernel's depth buffer is a grid of square pixels over the surface's screen box (256 wide, 512 above 2,000
    # triangles): a point whose class changes when moved one pixel is below its resolution and is not judged.
    pixel = float(np.ptp(occ[:, :2], axis=0).max()) / (occlusion.GRID if len(faces) <= occlusion.DENSE_TRIANGLES
                                                       else occlusion.DENSE_GRID)
    xy, hidden, ambiguous, owner, lengths = [], [], [], [], []
    for index, (i, j) in enumerate(edges):
        length = float(np.linalg.norm(v[j, :2] - v[i, :2]))
        n = max(16, int(np.ceil(length / (.002 * span))))
        t = (np.arange(n) + .5) / n
        points = v[i][None] + t[:, None] * (v[j] - v[i])[None]
        hid = ray_hidden(points, occ, faces, camera, tolerance)
        unsure = np.zeros(n, bool)
        for dx, dy in ((pixel, 0), (-pixel, 0), (0, pixel), (0, -pixel)):
            unsure |= ray_hidden(points + [dx, dy, 0.], occ, faces, camera, tolerance) != hid
        # Within 1.5 % of the span of a change (the kernel's grid and run filter) the class is not judged.
        change = np.flatnonzero(np.diff(hid.astype(int))) + .5
        along = t * length
        near = np.zeros(n, bool)
        for c in change:
            near |= np.abs(along - (c + .5) / n * length) < .015 * span
        xy.append(points[:, :2]); hidden.append(hid); ambiguous.append(near | unsure); owner.append(np.full(n, index))
        lengths.append(np.full(n, length / n))
    return SimpleNamespace(xy=np.concatenate(xy), hidden=np.concatenate(hidden), ambiguous=np.concatenate(ambiguous),
                           edge=np.concatenate(owner), length=np.concatenate(lengths), edges=edges, span=span,
                           pixel=pixel)


def point_segment_distance(points, a, b):
    best = np.full(len(points), np.inf)
    ab = b - a; denominator = np.maximum((ab * ab).sum(1), 1e-30)
    for start in range(0, len(a), 256):
        sa, sab, sd = a[start:start + 256], ab[start:start + 256], denominator[start:start + 256]
        t = np.clip(((points[:, None, :] - sa[None]) * sab[None]).sum(2) / sd[None], 0, 1)
        nearest = sa[None] + t[..., None] * sab[None]
        best = np.minimum(best, np.sqrt(((points[:, None, :] - nearest) ** 2).sum(2)).min(1))
    return best


def judge(settings, ref, seconds, frequency=30.):
    """The audio's plan and one cycle of beam samples against the reference."""
    inspection = inspect_cycle(settings, seconds, frequency)
    points, travel, hidden = inspection.points, np.asarray(inspection.travel), np.asarray(inspection.hidden)
    # Drawn: segments that take beam time (zero-length closing steps and zero-time steps draw nothing).
    drawn = ~travel & ~hidden & (np.diff(inspection.timing) > 0) & (np.linalg.norm(np.diff(points, axis=0), axis=1) > 0)
    a, b = points[:-1][drawn], points[1:][drawn]
    eps = .004 * ref.span
    clear_visible = ~ref.hidden & ~ref.ambiguous
    clear_hidden = ref.hidden & ~ref.ambiguous
    # Every clearly visible reference point lies on a drawn segment (nothing wrongly hidden).
    distance = point_segment_distance(ref.xy[clear_visible], a, b) if len(a) else np.full(clear_visible.sum(), np.inf)
    coverage = float(np.mean(distance <= eps)) if len(distance) else 1.
    # No drawn segment runs along a clearly hidden stretch: sample each drawn segment and find stretches that are near
    # hidden reference points and far from every visible one.
    fractions = (np.arange(8) + .5) / 8
    drawn_points = (a[:, None, :] + fractions[None, :, None] * (b - a)[:, None, :]).reshape(-1, 2) if len(a) else np.empty((0, 2))
    def near(points, mask, radius=eps):
        if not mask.any() or not len(points): return np.zeros(len(points), bool)
        target = ref.xy[mask]
        result = np.zeros(len(points), bool)
        for start in range(0, len(points), 1024):
            d = np.sqrt(((points[start:start + 1024, None, :] - target[None]) ** 2).sum(2)).min(1)
            result[start:start + 1024] = d <= radius
        return result
    # Within two depth-buffer pixels of a visible line (where edges meet, a visible run may end a pixel or two late:
    # the kernel samples two points a pixel and absorbs runs shorter than two samples) a stretch is not judged.
    reach = max(eps, 2 * ref.pixel)
    on_hidden_route = near(drawn_points, clear_hidden) & ~near(drawn_points, ~ref.hidden, reach)
    # The beam samples: none of the drawing samples lies on a clearly hidden stretch away from visible lines.
    segment = inspection.sample_segment
    drawing_samples = inspection.samples[~travel[segment] & ~hidden[segment]]
    on_hidden_samples = near(drawing_samples, clear_hidden) & ~near(drawing_samples, ~ref.hidden, reach)
    on_hidden_time = int(np.count_nonzero(hidden[segment]))
    return dict(coverage=round(coverage, 4), lingering_route=round(float(np.mean(on_hidden_route)) if len(on_hidden_route) else 0., 4),
                lingering_samples=int(np.count_nonzero(on_hidden_samples)), samples=int(len(drawing_samples)),
                samples_on_hidden_segments=on_hidden_time, hidden_segments=int(hidden.sum()), inspection=inspection)


def passes(result, coverage=.98):
    return (result['coverage'] >= coverage and result['lingering_route'] <= .005 and result['lingering_samples'] == 0
            and result['samples_on_hidden_segments'] == 0)


def show(result):
    return {k: v for k, v in result.items() if k != 'inspection'}


def grid_copies(shape, count_x, count_y, spacing_x, spacing_y):
    """The wireframe and surface of a Gridify (count_z 1) of `shape` as one object: every copy's edges, and all the
    copies' faces as one occluder (the user's decision of December 2, 2026: copies of one object hide each other where
    they overlap on screen). Offsets as transforms.apply_stack's Gridify: centred, in object space before the pose."""
    raw, edges, _ = se.shape_geometry(shape)
    occ, faces = hidden_lines.occluder_rest(shape)
    raw, edges, occ, faces = (np.asarray(x) for x in (raw, edges, occ, faces))
    parts = [[], [], [], []]
    for iy in range(int(count_y)):
        for ix in range(int(count_x)):
            offset = np.array([(ix - (count_x - 1) * .5) * spacing_x, (iy - (count_y - 1) * .5) * spacing_y, 0.])
            k = len(parts[0])
            parts[0].append(raw + offset); parts[1].append(edges + k * len(raw))
            parts[2].append(occ + offset); parts[3].append(faces + k * len(occ))
    return tuple(np.concatenate(part) for part in parts)


def hidden_edges(ref, share=.9):
    """Edges the reference hides along at least `share` of their length."""
    found = []
    for index in range(len(ref.edges)):
        mine = ref.edge == index
        if ref.hidden[mine].mean() >= share: found.append(index)
    return found


def sandbox(shapes, **settings):
    return Settings(shapes=tuple(shapes), drive='frequency', frequency=Param(110.), **settings)


# Fixtures ---------------------------------------------------------------------------------------------------------
def box(x0, x1, y0, y1, z0, z1):
    v = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return v, quads


def mug_obj():
    """A square mug: an open cup (outer and inner walls, bottom, rim) and a square handle ring on +X."""
    vertices, faces = [], []
    def add(vs, fs):
        base = len(vertices); vertices.extend(vs); faces.extend([tuple(base + i for i in f) for f in fs])
    o, i, bottom, top, floor = 1., .8, -1., 1., -.8
    # Outer walls and bottom (facing out), inner walls and floor (facing in), rim.
    ring = lambda r, y: [(-r, y, -r), (r, y, -r), (r, y, r), (-r, y, r)]
    ob, ot, ib, it = ring(o, bottom), ring(o, top), ring(i, floor), ring(i, top)
    vs = ob + ot + ib + it  # 0-3 outer bottom, 4-7 outer top, 8-11 inner floor, 12-15 inner top
    fs = [(0, 1, 2, 3)]  # bottom
    fs += [(k, (k + 1) % 4, 4 + (k + 1) % 4, 4 + k) for k in range(4)]  # outer walls
    fs += [(8, 11, 10, 9)]  # floor
    fs += [(8 + (k + 1) % 4, 8 + k, 12 + k, 12 + (k + 1) % 4) for k in range(4)]  # inner walls
    fs += [(4 + k, 4 + (k + 1) % 4, 12 + (k + 1) % 4, 12 + k) for k in range(4)]  # rim
    add(vs, fs)
    # The handle: top and bottom bars from the wall, and an outer bar, around a hole.
    for part in (box(1., 1.6, .4, .6, -.15, .15), box(1., 1.6, -.6, -.4, -.15, .15), box(1.4, 1.6, -.4, .4, -.15, .15)):
        add(*part)
    lines = [f'v {x:g} {y:g} {z:g}' for x, y, z in vertices]
    lines += ['f ' + ' '.join(str(k + 1) for k in f) for f in faces]
    return '\n'.join(lines) + '\n', 2 * len(faces)


def lines_only_obj():
    return 'v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 1\nl 1 2\nl 2 3\nl 3 4\nl 4 1\n'


def import_dialog(w, path, timeout=120):
    mesh = read_mesh(path)
    dialog = ModelImportDialog(w, mesh, source_triangles(mesh))
    dialog.show()
    import time
    deadline = time.monotonic() + timeout
    while dialog.ready_result() is None and time.monotonic() < deadline: wait(30)
    text = dialog.preview.text(); result = dialog.ready_result()
    dialog.close()
    assert result is not None, f'{path.name}: the import did not finish'
    return result[0], text


def hidden_by_splits(splits, edges, t):
    """Hidden at fractions t along each edge (a < b) from occlusion.visibility's runs; untested edges are visible."""
    keys = (edges[:, 0].astype(np.int64) << 32) | edges[:, 1]
    where = {int(k): n for n, k in enumerate(splits.keys)}
    out = np.zeros((len(edges), len(t)), bool)
    for e, key in enumerate(keys):
        n = where.get(int(key))
        if n is None: continue
        lo, hi = splits.start[n], splits.start[n + 1]
        cuts = splits.fractions[lo:hi]
        states = splits.hidden[lo + n:hi + n + 1]
        out[e] = states[np.searchsorted(cuts, t, side='right')]
    return out


with tempfile.TemporaryDirectory() as folder, \
        patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), \
        patch.object(q.Window, 'remember_file', lambda *args: None):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=SANDBOX))
    w.remember_workspace = w.remember_recent = False
    try:
        on_primary_screen(w)
        w.resize(1000, 700); w.show(); wait(150)
        print(f'occlusion kernel ready: {occlusion.ensure_compiled(120)}', flush=True)
        tilt = dict(rotation_x=25., rotation_y=40.)

        with check('hl1a-01'):
            w.show_panel(q.PANEL_SCENE); w.add_object('Cube'); w.scene_sections.setCurrentIndex(0); wait(50)
            assert w.hidden_lines_panel.isVisible() and w.hidden_lines.currentText() == 'Show'
            w.scene.settings = replace(w.scene.settings, shapes=(replace(w.scene.shape, **tilt),),
                                       drive='frequency', frequency=Param(110.))
            w.sync(); w.commit_scene_history(force=True); wait(30)
            box_ = w.hidden_lines
            box_.setFocus(); QTest.keyClick(box_, Qt.Key.Key_Down); QTest.keyClick(box_, Qt.Key.Key_Return); wait(50)
            assert w.scene.shape.hidden_lines and box_.currentText() == 'Hide'
            settings = w.output_settings()
            ref = reference(w.scene.shape, 0.)
            back = hidden_edges(ref)
            hide = judge(settings, ref, 0.)
            off = judge(replace(settings, shapes=(replace(w.scene.shape, hidden_lines=False),)), ref, 0.)
            # The freed time: drawing samples per unit of drawn length, Hide against Show.
            def density(result):
                insp = result['inspection']; travel = np.asarray(insp.travel); hidden = np.asarray(insp.hidden)
                lengths = np.linalg.norm(np.diff(insp.points, axis=0), axis=1)
                return result['samples'] / lengths[~travel & ~hidden].sum()
            gain = density(hide) / density(off)
            print(f'hl1a-01 back edges by ray cast {back}; Hide {show(hide)}; Show samples {off["samples"]}; '
                  f'drawing samples per unit length Hide/Show {gain:.3f}', flush=True)
            assert len(back) == 3, back
            assert passes(hide), show(hide)
            assert off['hidden_segments'] == 0
            assert gain >= 1.15, gain
            w.undo(); wait(30)
            assert not w.scene.shape.hidden_lines and box_.currentText() == 'Show'
            w.redo(); wait(30)
            assert w.scene.shape.hidden_lines and box_.currentText() == 'Hide'
            assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
            for kind in ('Tilting circle', 'Text'):
                w.add_object(kind); wait(40)
                assert not w.hidden_lines_panel.isVisible(), kind
            w.scene.selected = 0; w.sync(); wait(30)
            assert w.hidden_lines_panel.isVisible() and w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0

        with check('hl1a-02'):
            cube = Shape(solid='Cube', hidden_lines=True, rotation_x=25., spin_y=.5)
            settings = sandbox((cube,))
            sets, worst = set(), dict(coverage=1., lingering_route=0., lingering_samples=0, samples_on_hidden_segments=0)
            for frame in range(0, 120, 4):
                seconds = frame / 60
                ref = reference(cube, seconds)
                result = judge(settings, ref, seconds, 110.)
                sets.add(tuple(hidden_edges(ref)))
                worst = dict(coverage=min(worst['coverage'], judge(settings, ref, seconds)['coverage']),
                             lingering_route=max(worst['lingering_route'], result['lingering_route']),
                             lingering_samples=worst['lingering_samples'] + result['lingering_samples'],
                             samples_on_hidden_segments=worst['samples_on_hidden_segments'] + result['samples_on_hidden_segments'])
            # No lingering lines: the audio is stateless, a stretch rendered alone equals the same stretch of a long run.
            times = np.arange(RATE) / RATE
            long_run = se.render(times, settings)[0]
            se.scene_plan.cache_clear(); occlusion.cache_clear()
            alone = se.render(times[RATE // 2:RATE // 2 + 2400], settings)[0]
            stateless = float(np.max(np.abs(alone - long_run[RATE // 2:RATE // 2 + 2400])))
            modes = {}
            for mode in TRAVEL_MODES:
                for speed in (8., float('inf')):
                    machine = replace(settings, travel_mode=mode, travel_speed=speed)
                    shown = judge(replace(machine, shapes=(replace(cube, hidden_lines=False),)), reference(cube, .3), .3, 110.)
                    results = [judge(machine, reference(cube, s), s, 110.) for s in (.1, .3, .55)]
                    modes[f'{mode} @ {speed:g}'] = dict(
                        ok=all(passes(r, coverage=.95) for r in results) and shown['hidden_segments'] == 0,
                        lingering_samples=sum(r['lingering_samples'] for r in results),
                        coverage=min(r['coverage'] for r in results))
            print(f'hl1a-02 110 Hz spin: {len(sets)} distinct back-edge sets over 2 s; worst {worst}; stretch alone '
                  f'against the long run max |Δ| {stateless:.2e}; travel modes {modes}', flush=True)
            assert len(sets) >= 3, sets
            assert worst['coverage'] >= .95 and worst['lingering_route'] <= .005 and worst['lingering_samples'] == 0
            assert worst['samples_on_hidden_segments'] == 0
            assert stateless <= 1e-12, stateless
            assert all(m['ok'] for m in modes.values()), modes

        with check('hl1a-03'):
            text, triangles = mug_obj()
            mug_path = root / 'square_mug.obj'; mug_path.write_text(text, encoding='utf-8')
            mug, preview = import_dialog(w, mug_path)
            print(f'hl1a-03 mug dialog: {preview!r}', flush=True)
            assert f'Surfaces: {triangles:,} triangles for hidden lines' in preview, (triangles, preview)
            shape = Shape(solid=MODEL_OBJECT, model=mug, hidden_lines=True, rotation_x=35., rotation_y=-35.)
            settings = sandbox((shape,))
            results = {}
            partly = 0
            for name, pose in (('looking in', shape), ('handle side', replace(shape, rotation_x=20., rotation_y=60.)),
                               ('from below', replace(shape, rotation_x=-30., rotation_y=20.))):
                ref = reference(pose, 0.)
                result = judge(replace(settings, shapes=(pose,)), ref, 0., 10.)
                share = np.array([ref.hidden[ref.edge == e].mean() for e in range(len(ref.edges))])
                partly_here = int(np.count_nonzero((share > .1) & (share < .9)))
                partly += partly_here
                results[name] = dict(show(result), partly_hidden_edges=partly_here, hidden_share=round(float(ref.hidden.mean()), 3))
            print(f'hl1a-03 mug (concave cup and handle) {results}', flush=True)
            # A convex object's edges are hidden whole or not at all (bar silhouettes): partly hidden edges prove the
            # poses exercise concavity (the cup's inside and the handle's hole).
            assert partly >= 4, results
            assert all(passes(r) for r in results.values()), results
            # A glTF with faces: the dialog's Surfaces line.
            _, preview = import_dialog(w, FIXTURES / 'three_clips.gltf')
            assert 'Surfaces: ' in preview and 'triangles for hidden lines' in preview, preview
            # A lines-only OBJ.
            lines_path = root / 'lines.obj'; lines_path.write_text(lines_only_obj(), encoding='utf-8')
            _, preview = import_dialog(w, lines_path)
            print(f'hl1a-03 lines-only dialog: {preview!r}', flush=True)
            assert 'No surfaces: the file has lines only' in preview, preview
            # A scene saved before this version (scene version 35) with a model: the row is greyed, its tooltip.
            old_model = replace(mug, occluder_vertices=b'', occluder_triangles=b'')
            document = downgrade(af.scene_document(Settings(shapes=(Shape(solid=MODEL_OBJECT, model=old_model),)), 'drawing', ''),
                                 af.SCENE_VERSION - 1)
            old_path = root / 'model-0.93.34.scene.json'; old_path.write_text(json.dumps(document), encoding='utf-8')
            w.scene.mark_saved(); w.open_scene_path(str(old_path)); wait(60)
            w.show_panel(q.PANEL_SCENE); w.scene.selected = 0; w.sync(); wait(30)
            assert document['version'] == af.SCENE_VERSION - 1
            assert w.hidden_lines_panel.isVisible() and not w.hidden_lines.isEnabled(), 'old model row'
            assert w.hidden_lines.toolTip() == 'Import the model again to hide its lines', w.hidden_lines.toolTip()
            # A video trace: greyed, no surfaces.
            from tests.unit.golden_scenes import scene as golden_scene
            traced = next(x for x in golden_scene('video_trace').shapes if x.solid == VIDEO_TRACE_OBJECT)
            traced.trace.validate()
            w.scene.settings = replace(w.scene.settings, shapes=(replace(traced, hidden_lines=True),))
            w.scene.selected = 0; w.sync(); wait(30)
            assert w.hidden_lines_panel.isVisible() and not w.hidden_lines.isEnabled(), 'video trace row'
            assert w.hidden_lines.toolTip() == 'This object has no surfaces', w.hidden_lines.toolTip()
            w.scene.settings = replace(w.scene.settings, shapes=()); w.scene.selected = -1; w.sync(); wait(30)

        with check('hl1a-04'):
            dense_path = root / 'dense_12800.obj'; dense_path.write_text(dense_mesh_obj(80, 80), encoding='utf-8')
            # The default (Simplify to 10,000 checked): the wireframe and its surfaces are simplified together.
            simplified, preview = import_dialog(w, dense_path, timeout=300)
            print(f'hl1a-04 dense dialog, default: {preview!r}', flush=True)
            assert 'Result: 10,000 triangles' in preview and 'Surfaces: 10,000 triangles for hidden lines' in preview, preview
            # The full model (Simplify unchecked, confirmed): the surfaces alone are simplified, and the dialog says so.
            mesh = read_mesh(dense_path)
            dialog = ModelImportDialog(w, mesh, source_triangles(mesh)); dialog._confirm_full = lambda: True
            dialog.show(); dialog.checkbox.setChecked(False)
            import time
            deadline = time.monotonic() + 300
            while dialog.ready_result() is None and time.monotonic() < deadline: wait(30)
            preview = dialog.preview.text(); dense = dialog.ready_result()[0]; dialog.close()
            print(f'hl1a-04 dense dialog, full model: {preview!r}', flush=True)
            assert 'Surfaces: 10,000 triangles for hidden lines (simplified from 12,800)' in preview, preview
            # The same file with the full surface (the cap lifted for this reference only).
            with patch.object(model_object, 'OCCLUDER_MAX_TRIANGLES', 20000), \
                    patch.object(model_object, 'OCCLUDER_MAX_VERTICES', 60000):
                full = model_object.model_from_obj(dense_path.read_text(encoding='utf-8'), 'full')[0]
                full_points, full_faces = full.occluder_points, full.occluder_faces
            assert full.vertices == dense.vertices and full.edges == dense.edges, 'the wireframe must not depend on the cap'
            edges = np.sort(np.asarray(dense.edges), axis=1)
            t = (np.arange(32) + .5) / 32
            wrong_hidden = wrong_visible = total = 0.
            for angle in (0., 90., 180., 270.):
                shape = Shape(solid=MODEL_OBJECT, model=dense, rotation_x=25., rotation_y=angle)
                raw = np.asarray(dense.vertices, float)
                v = se.posed_object(0., shape, raw, include_depth=True)[0]
                simple = se.posed_object(0., shape, dense.occluder_points, include_depth=True, animate=False)[0]
                exact = se.posed_object(0., shape, full_points, include_depth=True, animate=False)[0]
                a = hidden_by_splits(occlusion._visibility_kernel(v, simple, dense.occluder_faces, edges), edges, t)
                b = hidden_by_splits(occlusion._visibility_kernel(v, exact, full_faces, edges), edges, t)
                length = np.linalg.norm(v[edges[:, 1], :2] - v[edges[:, 0], :2], axis=1)[:, None] / len(t)
                wrong_hidden += float((length * (a & ~b)).sum()); wrong_visible += float((length * (~a & b)).sum())
                total += float(length.sum() * len(t))
            wrongly = dict(wrongly_hidden=round(wrong_hidden / total, 4), wrongly_shown=round(wrong_visible / total, 4),
                           simplified_triangles=len(dense.occluder_faces))
            # An animated glTF with Hide: the hidden set moves with the pose, and matches the reference at each pose.
            walk_mesh = read_mesh(FIXTURES / 'low_poly_character_walk_cycle' / 'scene.gltf')
            walk_dialog = ModelImportDialog(w, walk_mesh, source_triangles(walk_mesh)); walk_dialog.show()
            deadline = time.monotonic() + 120
            while walk_dialog.ready_result() is None and time.monotonic() < deadline: wait(30)
            walk = walk_dialog.ready_result()[0]; walk_dialog.close()
            walker = Shape(solid=MODEL_OBJECT, model=walk.with_active(0), hidden_lines=True, rotation_y=30.)
            moving = {}
            for seconds in (0., .25, .5):
                ref = reference(walker, seconds)
                result = judge(sandbox((walker,)), ref, seconds, 10.)
                moving[seconds] = dict(show(result), hidden_share=round(float(ref.hidden.mean()), 3),
                                       mask=tuple(np.asarray(result['inspection'].hidden).nonzero()[0][:8]))
            # Play both with Hide in the window and count underruns (as the Performance HUD does).
            underruns = {}
            for name, model, steps in (('dense static', dense, (step('Rotate', x=25.),)),
                                       ('dense animated', animated_dense_model(), (step('Spin', y=.25),))):
                shape = Shape(solid=MODEL_OBJECT, model=model, hidden_lines=True, transforms=steps)
                w.scene.settings = replace(w.scene.settings, shapes=(shape,), drive='frequency', frequency=Param(110.))
                w.scene.selected = 0; w.sync(); wait(100)
                before = w.audio.underruns
                w.play(); wait(6000)
                playing = w.audio.running
                underruns[name] = dict(underruns=w.audio.underruns - before, played=playing)
                w.audio.stop(); wait(200)
            print(f'hl1a-04 dense 12,800-triangle file, 4 poses: {wrongly}; walk cycle with Hide '
                  f'{ {k: {x: y for x, y in v.items() if x != "mask"} for k, v in moving.items()} }; '
                  f'playing with Hide (6 s each) {underruns}', flush=True)
            problems = []
            if not all(passes(r, coverage=.95) for r in moving.values()):
                problems.append('walk cycle against the ray cast: ' + '; '.join(
                    f't={k:g} lingering samples {v["lingering_samples"]}, route {v["lingering_route"]}, coverage {v["coverage"]}'
                    for k, v in moving.items()))
            if len({m['mask'] for m in moving.values()}) <= 1: problems.append('the hidden set does not move with the pose')
            if not all(u['played'] and u['underruns'] == 0 for u in underruns.values()): problems.append(f'playback {underruns}')
            assert not problems, ' | '.join(problems)

        with check('hl1a-05'):
            results = {}
            # Perspective, then Spin: hiding follows the projected shape (reciprocal depth in the reference).
            persp = Shape(solid='Cube', hidden_lines=True, shape_size=.4, rotation_x=20.,
                          transforms=(new_transform('Perspective'), step('Spin', y=.5)))
            for seconds in (0., .3, .7):
                ref = reference(persp, seconds)
                results[f'perspective+spin t={seconds:g}'] = show(judge(sandbox((persp,)), ref, seconds))
            perspective_ok = all(passes(r) for r in results.values())
            # Approximate steps: the note shows; Hide draws a part of the Show drawing, hiding a plausible share.
            base = Shape(solid='Cube', hidden_lines=True, **tilt)
            approximate = {}
            for label, steps in (('Fourier', (new_transform('Fourier'),)),
                                 ('Subdivide + Twist', (step('Subdivide', pieces=6.), step('Twist', y=60.))),
                                 ('Wobble noise', (replace(new_transform('Noise'), noise=NoiseOptions(rate='Wobble')),))):
                shape = replace(base, transforms=steps)
                w.scene.settings = replace(w.scene.settings, shapes=(shape,)); w.scene.selected = 0; w.sync(); wait(30)
                note = w.hidden_lines_note.isVisible()
                on = inspect_cycle(sandbox((shape,)), 0., 30.)
                off = inspect_cycle(sandbox((replace(shape, hidden_lines=False),)), 0., 30.)
                drawn_on = ~np.asarray(on.travel) & ~np.asarray(on.hidden)
                drawn_off = ~np.asarray(off.travel)
                span = float(np.ptp(off.points, axis=0).max())
                samples = on.samples[drawn_on[on.sample_segment]]
                apart = point_segment_distance(samples, off.points[:-1][drawn_off], off.points[1:][drawn_off])
                lengths = np.linalg.norm(np.diff(on.points, axis=0), axis=1)
                share = float(lengths[np.asarray(on.hidden)].sum() / lengths[~np.asarray(on.travel)].sum())
                # The ray cast of the posed stack (pointwise steps applied to the cube's own edges and faces; Fourier
                # replaces the route, so it has no such reference and is printed only).
                ref = reference(shape, 0.)
                expected = None if label == 'Fourier' else round(float((ref.hidden * ref.length).sum() / ref.length.sum()), 3)
                over_time = [round(float(np.linalg.norm(np.diff(x.points, axis=0), axis=1)[np.asarray(x.hidden)].sum() /
                                         np.linalg.norm(np.diff(x.points, axis=0), axis=1)[~np.asarray(x.travel)].sum()), 3)
                             for x in (inspect_cycle(sandbox((shape,)), t_, 30.) for t_ in (.5, 1.))]
                approximate[label] = dict(note=note, hidden_length_share=round(share, 3), later=over_time,
                                          ray_cast_share=expected,
                                          samples_off_the_show_drawing=int(np.count_nonzero(apart > .004 * span)))
            # Plausible: the note shows, Hide draws only part of the Show drawing, and where a reference exists the
            # hidden share stays within 0.1 of the ray cast's at every time (Fourier: printed, a person's judgement).
            approximate_ok = all(a['note'] and a['samples_off_the_show_drawing'] == 0 and
                                 (a['ray_cast_share'] is None or
                                  all(abs(x - a['ray_cast_share']) <= .1 for x in (a['hidden_length_share'], *a['later'])))
                                 for a in approximate.values())
            # Gridify (the user's decision of December 2, 2026): each copy hides its own back edges, and where copies
            # overlap on screen the nearer one hides the lines behind it. Overlapping grids are judged against the ray
            # cast with every copy's surface as one occluder; grids whose copies don't overlap hide exactly what that
            # many single cubes hide.
            single = inspect_cycle(sandbox((base,)), 0., 30.)
            def hidden_length(insp):
                lengths = np.linalg.norm(np.diff(insp.points, axis=0), axis=1)
                return float(lengths[np.asarray(insp.hidden)].sum())
            overlapping = {}
            for label, (cx, cy, gap) in (('3×2 at 0.8', (3, 2, .8)), ('3×2 at 1.5', (3, 2, 1.5)), ('default 2×2 at 1.2', (2, 2, 1.2))):
                grid = replace(base, transforms=(step('Gridify', count_x=float(cx), count_y=float(cy), spacing_x=gap, spacing_y=gap),))
                ref = reference(base, 0., geometry=grid_copies(base, cx, cy, gap, gap))
                result = judge(sandbox((grid,)), ref, 0.)
                overlapping[label] = dict(show(result), ok=passes(result),
                                          hidden_vs_single=round(hidden_length(result['inspection']) / (cx * cy * hidden_length(single)), 4))
            apart = {}
            for gap in (3., 6.):
                spaced = replace(base, transforms=(step('Gridify', count_x=3., count_y=2., spacing_x=gap, spacing_y=gap),))
                apart[gap] = round(hidden_length(inspect_cycle(sandbox((spaced,)), 0., 30.)) / (6 * hidden_length(single)), 4)
            # Path Start/Trace: Hide draws the same piece of the cube as Show does.
            window_shape = replace(base, path_start=Param(.17), path_trace=Param(.45))
            on = inspect_cycle(sandbox((window_shape,)), 0., 30.)
            off = inspect_cycle(sandbox((replace(window_shape, hidden_lines=False),)), 0., 30.)
            drawn_on = ~np.asarray(on.travel) & ~np.asarray(on.hidden)
            drawn_off = ~np.asarray(off.travel)
            span = float(np.ptp(off.points, axis=0).max())
            samples = on.samples[drawn_on[on.sample_segment]]
            outside = int(np.count_nonzero(point_segment_distance(samples, off.points[:-1][drawn_off], off.points[1:][drawn_off]) > .004 * span))
            ref = reference(window_shape, 0.)
            visible_window = ref.xy[~ref.hidden & ~ref.ambiguous]
            on_window = point_segment_distance(visible_window, off.points[:-1][drawn_off], off.points[1:][drawn_off]) <= .004 * span
            missing = point_segment_distance(visible_window[on_window], on.points[:-1][drawn_on], on.points[1:][drawn_on]) > .004 * span
            print(f'hl1a-05 {results}; approximate {approximate}; Gridify overlapping {overlapping}; apart (hidden length / six cubes) {apart}; '
                  f'Path window: Hide samples off the Show piece {outside}, visible window points not drawn '
                  f'{int(missing.sum())}/{int(on_window.sum())}', flush=True)
            problems = []
            if not perspective_ok: problems.append(f'Perspective + Spin {results}')
            if not approximate_ok:
                problems.append('approximate: ' + '; '.join(
                    f'{k} hidden share {v["hidden_length_share"]} then {v["later"]} (ray cast {v["ray_cast_share"]}), note {v["note"]}'
                    for k, v in approximate.items()))
            if not all(g['ok'] for g in overlapping.values()):
                problems.append(f'Gridify overlapping copies against the all-copies ray cast: {overlapping}')
            if any(abs(r - 1) > .02 for r in apart.values()):
                problems.append(f'Gridify copies apart: hidden length / six cubes {apart}')
            if not (outside == 0 and missing.mean() <= .02): problems.append(f'Path window: {outside} samples off the Show piece, {missing.mean():.3f} of it missing')
            assert not problems, ' | '.join(problems)

        with check('hl1a-06'):
            cube = Shape(solid='Cube', hidden_lines=True, **tilt)
            w.scene.settings = replace(w.scene.settings, shapes=(cube,)); w.scene.selected = 0; w.sync(); wait(40)
            w.inspect_action.trigger(); wait(200)
            panel = w.inspector
            assert panel.active and panel.inspection is not None, panel.error
            insp = panel.inspection
            hidden, travel = np.asarray(insp.hidden), np.asarray(insp.travel)
            assert hidden.any()
            assert np.all(np.diff(insp.timing)[hidden] == 0), 'hidden runs must take no time'
            segment = insp.sample_segment
            assert not hidden[segment].any(), 'no sample on a hidden run'
            share = insp.shares[0]
            visible_samples = int(np.count_nonzero(~travel[segment] & ~hidden[segment] & ~insp.sample_held))
            assert share.samples == visible_samples, (share.samples, visible_samples)
            # Dotted: the panel's route layer draws hidden runs as 2-on 4-off dots, not as solid strokes.
            for _ in range(20):
                if panel.geometry_key is not None: break
                w.timer.start(); wait(60)
            w.timer.stop()
            assert panel.geometry_key is not None, 'the inspector drew no frame'
            wd, h, scale = panel.geometry_key[3:6]
            route_layer = np.asarray(panel.geometry[1][0])
            points = ci_view._screen(insp.points, wd, h, scale)
            dotted = ci_view.route_strokes(points, travel, 1., hidden=hidden)
            solid = ci_view.route_strokes(points, travel, 1.)
            dots = ci_view.dashes(points[:-1][hidden], points[1:][hidden], dash=2., gap=4.)
            print(f'hl1a-06 hidden runs {int(hidden.sum())}, object share {share.share:.3f} with {share.samples} samples of '
                  f'{insp.count}; the panel route layer {len(route_layer)} triangles, equal to dotted hidden runs '
                  f'{np.array_equal(route_layer, dotted)}, equal to all solid {np.array_equal(route_layer, solid)}; '
                  f'{len(dots[1]) // 1 if len(dots) > 1 else 0} dot pieces at {wd}x{h}, scale {scale:g}', flush=True)
            assert np.array_equal(route_layer, dotted) and not np.array_equal(route_layer, solid)
            w.close_inspector(); wait(50)

        with check('hl1a-07'):
            cube = Shape(solid='Cube', hidden_lines=True, **tilt)
            model_shape = Shape(solid=MODEL_OBJECT, model=mug, hidden_lines=True, position_x=.5)
            w.scene.settings = replace(w.scene.settings, shapes=(cube, model_shape))
            target = root / 'hidden.scene.json'; w.scene.path = target
            assert w.save_scene()
            w.scene.settings = replace(w.scene.settings, shapes=()); w.scene.mark_saved()
            w.open_scene_path(str(target)); wait(60)
            reopened = w.scene.settings.shapes
            assert [s.hidden_lines for s in reopened] == [True, True], [s.hidden_lines for s in reopened]
            assert reopened[1].model.has_occluder and reopened[1].model.occluder_triangles == mug.occluder_triangles
            assert reopened[1].model.occluder_vertices == mug.occluder_vertices
            # A project: the clip keeps both; copy and paste the clip.
            w.set_workspace(COMPOSER); wait(50)
            project = Project(bpm=120., notes=(Note(0., 8., 57),), clips=(Clip(0., 4., Settings(shapes=(cube, model_shape))),))
            w.set_project(project); w.commit_history(); wait(50)
            project_path = root / 'hidden.project.json'
            w.project_path = project_path
            assert w.save_project()
            w.set_project(replace(project, clips=(replace(project.clips[0], settings=Settings()),)))
            w.project_dirty = False  # The blank stand-in needs no saving (no prompt).
            w.open_project_path(str(project_path)); wait(80)
            clip = w.project.clips[0]
            assert [s.hidden_lines for s in clip.settings.shapes] == [True, True]
            assert clip.settings.shapes[1].model.occluder_triangles == mug.occluder_triangles
            view = w.composer_panel.timeline
            w.select_clip(0); wait(30)
            view.selected_clip, view.focus_kind = 0, 'clips'
            assert view.copy_selection(), 'Copy found nothing selected'
            view.playhead = 4.
            count = len(w.project.clips)
            view.paste(); wait(50)
            assert len(w.project.clips) == count + 1, len(w.project.clips)
            pasted = w.project.clips[-1]
            assert [s.hidden_lines for s in pasted.settings.shapes] == [True, True]
            assert pasted.settings.shapes[1].model.occluder_triangles == mug.occluder_triangles
            print(f'hl1a-07 scene and project reopened with Hide and the model surfaces; pasted clip at '
                  f'{pasted.start:g} keeps both', flush=True)
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
