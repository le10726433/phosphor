"""Surface topology and import payloads, without changing wireframe output."""
from collections import Counter
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np

from phosphor.engine import hidden_lines, model_object, solids
from phosphor.engine.mesh_formats import AnimationSource, read_mesh
from phosphor.engine.model_animation import ModelAnimation, Playback
from phosphor.engine.model_object import MODEL_OBJECT, OCCLUDER_MAX_TRIANGLES, OCCLUDER_BOUND
from phosphor.engine.signal_engine import Shape
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT
from tests.fixtures.dense_mesh import dense_mesh_obj
from tests.unit.test_model_animation import model, clips_model, source, FIXTURE


def face_edges(triangles):
    return Counter(tuple(sorted((int(a), int(b)))) for triangle in triangles
                   for a, b in zip(triangle, np.roll(triangle, -1)))


class SolidSurfacesTests(unittest.TestCase):
    def test_approximate(self):
        from phosphor.engine.transforms import new_transform
        fourier, subdivide, twist, noise = (new_transform(k) for k in ('Fourier', 'Subdivide', 'Twist', 'Noise'))
        wobble = replace(noise, noise=replace(noise.noise, rate='Wobble'))
        for stack, expected in (((fourier,), True), ((subdivide, twist), True), ((twist,), False),
                                ((wobble,), True), ((noise,), False), ((twist, subdivide), False),
                                ((replace(fourier, enabled=False),), False)):
            with self.subTest(stack=stack):
                shape = Shape(solid='Cube', transforms=stack)
                self.assertEqual(hidden_lines.approximate(shape), expected)
                self.assertFalse(hidden_lines.approximate(replace(shape, stack_bypassed=True)))
        from phosphor.engine.transforms import Param
        translate = new_transform('Translate')
        for expression, names, expected in (('0.1*s', (), True), ('sin(t)', (), False), ('s2', ('s2',), False)):
            reading = translate.with_param('x', Param(0., expression=expression))
            shape = Shape(solid='Cube', transforms=(reading,))
            self.assertEqual(hidden_lines.approximate(shape, names=names), expected)
            for bypassed in (False, True):
                plain = Shape(solid='Cube', stack_bypassed=bypassed)
                if not names: self.assertEqual(hidden_lines.approximate(plain, (reading,)), expected)
        for bypassed in (False, True):
            self.assertTrue(hidden_lines.approximate(Shape(solid='Cube', stack_bypassed=bypassed), (wobble,)))

    def test_topology(self):
        self.assertEqual(solids.FACED_SOLIDS,
                         ('Cube', 'Tetrahedron', 'Octahedron', 'Dodecahedron', 'Icosahedron',
                          'Hexagonal prism', 'Square pyramid', 'Geodesic sphere', 'Torus', 'Möbius strip'))
        for name in solids.FACED_SOLIDS:
            with self.subTest(name=name):
                points, edges = solids.geometry(name)
                triangles = solids.faces(name)
                self.assertIs(triangles, solids.faces(name))
                self.assertEqual(triangles.dtype, np.int64)
                self.assertEqual(triangles.shape[1], 3)
                self.assertFalse(triangles.flags.writeable)
                self.assertTrue(np.all((triangles >= 0) & (triangles < len(points))))
                counts = face_edges(triangles)
                if name == 'Möbius strip':
                    boundary = {tuple(sorted((i, i+1))) for i in range(31)}
                    boundary |= {tuple(sorted((32+i, 33+i))) for i in range(31)}
                    boundary |= {(31, 32), (0, 63)}
                    self.assertEqual({e for e, n in counts.items() if n == 1}, boundary)
                    self.assertTrue(all(n in (1, 2) for n in counts.values()))
                else:
                    self.assertEqual(set(counts.values()), {2})
                    if name != 'Torus':
                        self.assertTrue({tuple(sorted(e)) for e in edges} <= counts.keys())
        for name in solids.SOLIDS:
            if name not in solids.FACED_SOLIDS:
                self.assertIsNone(solids.faces(name), name)

    def test_availability(self):
        imported, _ = model_object.model_from_obj('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3')
        old = replace(imported, occluder_vertices=b'', occluder_triangles=b'')
        cases = [(Shape(solid='Cube', hidden_lines=True), True, None),
                 (Shape(solid='Torus', hidden_lines=True), True, None),
                 (Shape(solid='Octant sphere', model=imported, hidden_lines=True), False, hidden_lines.NO_SURFACES),
                 (Shape(solid='Text', hidden_lines=True), False, hidden_lines.NO_SURFACES),
                 (Shape(solid=MODEL_OBJECT, model=imported, hidden_lines=True), True, None),
                 (Shape(solid=MODEL_OBJECT, model=old, hidden_lines=True), False, hidden_lines.OLD_MODEL),
                 (Shape(solid=MODEL_OBJECT, model=None), False, hidden_lines.OLD_MODEL),
                 (Shape(solid=VIDEO_TRACE_OBJECT, trace=None, hidden_lines=True), False, hidden_lines.NO_SURFACES)]
        for shape, expected, reason in cases:
            with self.subTest(solid=shape.solid, reason=reason):
                self.assertEqual(hidden_lines.has_surfaces(shape), expected)
                self.assertEqual(hidden_lines.hides(shape), expected)
                self.assertEqual(hidden_lines.unavailable_reason(shape), reason)
                rest = hidden_lines.occluder_rest(shape)
                if expected:
                    self.assertEqual(rest[0].dtype, np.float64)
                    self.assertEqual(rest[1].dtype, np.int64)
                else:
                    self.assertIsNone(rest)
        self.assertFalse(hidden_lines.hides(Shape(solid='Cube', hidden_lines=False)))


class ImportSurfacesTests(unittest.TestCase):
    def test_full_occluder_and_unchanged_edges(self):
        vertices, faces, lines = model_object.parse_obj(dense_mesh_obj(20, 20))
        imported, report = model_object.model_from_mesh(vertices, faces, lines)
        self.assertEqual(len(imported.occluder_faces), 800)
        self.assertEqual(report.occluder_triangles, 800)
        self.assertEqual(report.occluder_source_triangles, 800)
        self.assertEqual(report.occluder_note, '')
        points, welded = model_object._weld(vertices)
        kept, _, _ = model_object.reduce_edges(model_object._edge_scores(points, faces, lines, welded))
        used = sorted({v for edge in kept for v in edge})
        local = points[used]
        local = local-(local.min(axis=0)+local.max(axis=0))/2
        local = local/float(np.linalg.norm(local, axis=1).max())
        np.testing.assert_array_equal(imported.vertices, local)
        index = {v: i for i, v in enumerate(used)}
        self.assertEqual(imported.edges, tuple(sorted((index[a], index[b]) for a, b in kept)))
        distances = np.linalg.norm(local[:, None]-imported.occluder_points, axis=2)
        self.assertLessEqual(distances.min(axis=1).max(), np.finfo(np.float32).eps)

    def test_capped_occluder(self):
        imported, report = model_object.model_from_obj(dense_mesh_obj(80, 80))
        self.assertLessEqual(len(imported.occluder_faces), OCCLUDER_MAX_TRIANGLES)
        self.assertEqual(report.occluder_source_triangles, 12800)
        self.assertEqual(report.occluder_note, 'simplified')
        imported.validate()

    def test_lines_only(self):
        imported, report = model_object.model_from_obj('v 0 0 0\nv 1 0 0\nl 1 2')
        self.assertFalse(imported.has_occluder)
        self.assertEqual(report.occluder_note, 'lines')
        self.assertEqual(report.occluder_triangles, 0)

    def test_simplified_wireframe_source_and_indices(self):
        vertices, faces, lines = model_object.parse_obj(dense_mesh_obj(20, 20))
        used, occ = [], []
        imported, report = model_object.model_from_mesh(vertices, faces, lines, simplify_to=300,
                                                        vertex_indices=used, occluder_indices=occ)
        self.assertEqual(report.occluder_source_triangles, report.result_triangles)
        self.assertEqual(len(occ), len(imported.occluder_points))
        raw = np.asarray(vertices)[used]
        centre = (raw.min(axis=0)+raw.max(axis=0))/2
        radius = np.linalg.norm(raw-centre, axis=1).max()
        np.testing.assert_allclose(imported.occluder_points, (np.asarray(vertices)[occ]-centre)/radius,
                                   atol=np.finfo(np.float32).eps)

    def test_animation_occluders(self):
        for imported in (model(), clips_model()):
            with self.subTest(name=imported.name, clips=len(imported.all_clips())):
                self.assertTrue(imported.has_occluder)
                imported.validate()
                for clip in imported.all_clips():
                    self.assertIsNotNone(clip.occluder)
                    self.assertEqual(clip.occluder.vertex_count, len(imported.occluder_points))
                    tolerance = np.max(np.ptp(np.asarray(clip.occluder.box), axis=0))/65535.
                    np.testing.assert_allclose(clip.occluder.frames[0], imported.occluder_points,
                                               atol=tolerance+np.finfo(np.float32).eps)
                shape = Shape(solid=MODEL_OBJECT, model=imported, animation=Playback())
                np.testing.assert_array_equal(hidden_lines.occluder_at(shape, .25, 120.)[0],
                                               imported.animation.occluder.at(.25, shape.animation, 120.))

    def test_wireframe_animation_unchanged(self):
        src = source()
        frames = src.bake(0)
        used = []
        model_object.model_from_mesh(frames[0], src.faces, src.lines, simplify_to=300, vertex_indices=used)
        frames = frames[:, used]
        low, high = frames.min(axis=(0, 1)), frames.max(axis=(0, 1))
        frames = frames-(low+high)/2
        payload = ModelAnimation.from_frames(frames/np.linalg.norm(frames, axis=2).max(), 30., src.animations[0].duration)
        self.assertEqual(model().animation.data, payload.data)
        self.assertEqual(model().animation.box, payload.box)
        np.testing.assert_array_equal(model().vertices, payload.frames[0])
        src = read_mesh(FIXTURE.parents[1] / 'three_clips.gltf').animation_source
        with patch.object(model_object.Model, 'encode_occluder', return_value=(b'', b'')):
            old, _ = src.clips_model(src.picker, 0)
        current = clips_model()
        self.assertEqual(current.vertices, old.vertices)
        self.assertEqual(current.edges, old.edges)
        for actual, expected in zip(current.all_clips(), old.all_clips()):
            self.assertEqual(actual.data, expected.data)
            self.assertEqual(actual.box, expected.box)

    def test_animation_budget_and_bounds(self):
        imported, report = model_object.model_from_obj(dense_mesh_obj(20, 20))
        rest = imported.occluder_points
        frames = [np.stack((rest, rest))]*2
        wire = [np.zeros((2, 2, 3))]*2
        with patch('phosphor.engine.model_animation.MAX_FRAME_BYTES', 12*(102+2)):
            fitted, result, clips = AnimationSource._fit_occluder(imported, report, rest, frames, wire)
        self.assertTrue(fitted.has_occluder)
        self.assertLessEqual(len(fitted.occluder_points), 102)
        self.assertEqual(result.occluder_note, 'simplified')
        self.assertTrue(all(f.shape[1] == len(fitted.occluder_points) for f in clips))
        with patch('phosphor.engine.model_animation.MAX_FRAME_BYTES', 12*(2+2)):
            fitted, result, clips = AnimationSource._fit_occluder(imported, report, rest, frames, wire)
        self.assertFalse(fitted.has_occluder)
        self.assertEqual(result.occluder_note, 'animation')
        self.assertEqual(clips, [None, None])
        outside = frames[0].copy()
        outside[1, 0, 0] = OCCLUDER_BOUND+1
        fitted, result, clips = AnimationSource._fit_occluder(imported, report, rest, [frames[0], outside], wire)
        self.assertFalse(fitted.has_occluder)
        self.assertEqual(result.occluder_note, 'bounds')
        self.assertEqual(clips, [None, None])


class ReviewFixTests(unittest.TestCase):
    def test_unsimplifiable_surfaces_are_dropped_not_fatal(self):
        """Loose triangles the simplifier can't merge: the import keeps its wireframe, without surfaces."""
        from phosphor.engine.model_object import model_from_obj, OCCLUDER_MAX_TRIANGLES
        count = OCCLUDER_MAX_TRIANGLES + 5
        lines = []
        for k in range(count):
            x, y = k % 101, k // 101
            lines += [f'v {x} {y} 0', f'v {x+.5} {y} 0', f'v {x} {y+.5} {(k % 7)*.1}']
        lines += [f'f {3*k+1} {3*k+2} {3*k+3}' for k in range(count)]
        model, report = model_from_obj(chr(10).join(lines), 'Loose')
        model.validate()
        self.assertEqual((report.occluder_note, model.has_occluder), ('size', False))

    def test_clip_occluder_without_model_surfaces_is_refused_on_read(self):
        from tests.unit.test_model_animation import model
        document = model().document()
        document.pop('occluder_vertices'); document.pop('occluder_triangles')
        self.assertIn('occluder', document['animation'])
        with self.assertRaisesRegex(ValueError, 'Model surfaces do not match the model'):
            model_object.Model.read(document)


if __name__ == '__main__':
    unittest.main()
