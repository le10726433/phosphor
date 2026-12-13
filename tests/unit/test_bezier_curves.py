from tests.unit.scene_versions import downgrade
import unittest
from dataclasses import replace
from unittest import mock

import numpy as np

from phosphor.engine.curve_geometry import curve_spans, pen_controls
from phosphor.engine.custom_shape import Curve, Drawing, bezier_handles, compiled, paths, CUSTOM_OBJECT
from phosphor.engine.signal_engine import Settings, Shape, world_motion_route, world_motion_tangents
from phosphor.storage import app_files
from phosphor.storage.app_files import BEZIER_VERSION, SCENE_VERSION, scene_document, scene_from_document


def drawing(points, ids=None):
    ids = tuple(range(len(points))) if ids is None else ids
    return Drawing('Bezier', tuple((i, *p) for i, p in enumerate(points)),
                   curves=(Curve('Bezier', tuple(ids)),))


class BezierTests(unittest.TestCase):
    def setUp(self):
        self.open = drawing(((0., 0.), (.2, .8), (.8, .8), (1., 0.),
                             (1.2, -.8), (1.8, -.8), (2., 0.)))
        controls = pen_controls([(0., 0.), (1., 0.), (.5, 1.)], [None] * 3, True)
        self.closed = drawing(controls[:-1], (*range(9), 0))

    def test_pen_controls(self):
        self.assertEqual(pen_controls([(0, 0), (3, 0)], [None, None], False),
                         [(0, 0), (1, 0), (2, 0), (3, 0)])
        controls = pen_controls([(0, 0), (3, 0), (6, 0)], [(0, 1)] * 3, False)
        self.assertEqual(controls, [(0, 0), (0, 1), (3, -1), (3, 0),
                                    (3, 1), (6, -1), (6, 0)])
        closed = pen_controls([(0, 0), (3, 0), (0, 3)], [None] * 3, True)
        self.assertEqual(len(closed), 10)
        self.assertEqual(closed[0], closed[-1])
        self.assertEqual(closed[-3:], [(0, 2), (0, 1), (0, 0)])
        for anchors, outs, closed in [([(0, 0)], [None], False),
                                       ([(0, 0), (1, 0)], [None] * 2, True),
                                       ([(0, 0), (1, 0)], [None], False)]:
            with self.assertRaises(ValueError):
                pen_controls(anchors, outs, closed)

    def test_bezier_validates_and_flattens(self):
        self.open.validate()
        chain, = paths(self.open)
        np.testing.assert_array_equal(chain[0], (0, 0))
        np.testing.assert_array_equal(chain[-1], (2, 0))
        coords = tuple(n[1:] for n in self.open.nodes)
        spans = curve_spans('Bezier', coords)
        self.assertEqual(len(spans), 2)
        t = np.linspace(0, 1, 20001)[:, None]
        for j, span in enumerate(spans):
            p = np.array(coords[3*j:3*j+4])
            exact = (1-t)**3*p[0] + 3*(1-t)**2*t*p[1] + 3*(1-t)*t*t*p[2] + t**3*p[3]
            for point in span:
                self.assertLess(np.linalg.norm(exact-point, axis=1).min(), .002)
            # Check the chord approximation too, between flattened vertices.
            a, delta = span[:-1], np.diff(span, axis=0)
            u = np.clip(((exact[:, None]-a)*delta).sum(axis=2)/(delta*delta).sum(axis=1), 0, 1)
            distances = np.linalg.norm(exact[:, None]-(a+u[:, :, None]*delta), axis=2)
            self.assertLess(distances.min(axis=1).max(), .002)

    def test_handles_not_traced(self):
        vertices, _, route, _ = compiled(self.open)
        for i in bezier_handles(self.open):
            handle = np.array(self.open.nodes[i][1:])
            self.assertFalse(np.any(np.all(vertices[:, :2] == handle, axis=1)))
        self.assertIn(0, route)
        self.assertIn(2, route)
        self.open.move(1, 0, 0).validate()
        self.assertEqual(bezier_handles(self.open), frozenset((1, 2, 4, 5)))

    def test_closed_bezier_routes_once(self):
        self.closed.validate()
        _, edges, route, travel = compiled(self.closed)
        self.assertEqual(route[0], route[-1])
        self.assertEqual(len(route), len(edges)+1)
        self.assertFalse(travel)
        self.assertEqual(len({tuple(sorted(e)) for e in zip(route, route[1:])}), len(edges))

    def test_invalid_bezier(self):
        curve, = self.open.curves
        bad = [replace(self.open, curves=(replace(curve, nodes=(0, 1, 3)),)),
               replace(self.open, curves=(curve, Curve('Bezier', (3, 1, 5, 6)))),
               replace(self.open, edges=((1, 6),)),
               replace(self.open, curves=(replace(curve, side=-1),)),
               drawing([(0., 0.)] * 4),
               replace(self.open, curves=(replace(curve, nodes=(0, 1, 2, 0)),)),
               replace(self.open, curves=(Curve('Bezier', (0, 1, 2, 3, 4, 5, 3)),))]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                value.validate()

    def test_delete_anchor_and_handle(self):
        joined = self.open.delete(3).validate()
        self.assertEqual(joined.curves[0].nodes, (0, 1, 5, 6))
        self.assertEqual({n[0] for n in joined.nodes}, {0, 1, 5, 6})
        with self.assertRaisesRegex(ValueError, 'Delete the anchor point, not its handle.'):
            self.open.delete(1)
        with self.assertRaisesRegex(ValueError, 'Select an anchor point.'):
            self.open.detach(1, 0)
        single = drawing([(0, 0), (0, 1), (1, 1), (1, 0)])
        for end in (0, 3):
            removed = single.delete(end).validate()
            self.assertFalse(removed.curves)
            self.assertFalse(bezier_handles(removed))
            self.assertEqual(len(removed.nodes), 1)
        for end in (0, 6):
            self.assertEqual(len(self.open.delete(end).validate().curves[0].nodes), 4)
        for anchor in (0, 3, 6):
            joined = self.closed.delete(anchor).validate()
            self.assertEqual(len(joined.curves[0].nodes), 7)
            self.assertEqual(joined.curves[0].nodes[0], joined.curves[0].nodes[-1])
            # A closed two-segment curve has only one anchor after deletion.
            remaining = joined.delete(joined.curves[0].nodes[0]).validate()
            self.assertFalse(remaining.curves)
            self.assertEqual(len(remaining.nodes), 1)

    def test_motion_guide_middle_anchor_tangents(self):
        for sharp in (True, False):
            with self.subTest(sharp=sharp):
                incoming, outgoing = ((0., 0.), (0., 0.)) if sharp else ((-.2, -.2), (.2, .2))
                value = drawing(((-1., 0.), (-.5, 0.), incoming, (0., 0.),
                                 outgoing, (0., .5), (0., 1.)))
                guide = Shape(solid=CUSTOM_OBJECT, custom=replace(value, motion_path=True))
                points, _ = world_motion_route(guide)
                tangents = world_motion_tangents(guide)
                middle, = np.flatnonzero(np.linalg.norm(points, axis=1) < 1e-10)
                directions = np.diff(points, axis=0)
                directions /= np.linalg.norm(directions, axis=1)[:, None]
                if sharp:
                    np.testing.assert_allclose(tangents[middle-1, 1], directions[middle-1], atol=1e-12)
                    np.testing.assert_allclose(tangents[middle, 0], directions[middle], atol=1e-12)
                    self.assertFalse(np.allclose(tangents[middle-1, 1], tangents[middle, 0]))
                else:
                    np.testing.assert_allclose(tangents[middle-1, 1], tangents[middle, 0], atol=1e-12)
                    self.assertFalse(np.allclose(tangents[middle-1, 1], directions[middle-1]))

    def test_join_refused_for_handles(self):
        value = replace(self.open, nodes=(*self.open.nodes, (7, 3., 0.), (8, 4., 0.)), edges=((7, 8),))
        for node, target in ((1, 7), (7, 1), (1, 1)):
            with self.assertRaisesRegex(ValueError, 'Bézier handles cannot be joined to other points.'):
                value.move(node, 3, 0, join=target)

    def test_scene_version_gate(self):
        self.assertLessEqual(BEZIER_VERSION, SCENE_VERSION)
        self.assertIn(SCENE_VERSION, app_files.READABLE_SCENE_VERSIONS)
        for solid in (CUSTOM_OBJECT, 'Text'):
            settings = Settings(shapes=(Shape(solid=solid, custom=self.open),))
            document = scene_document(settings, 'drawing', '')
            self.assertEqual(document['version'], SCENE_VERSION)
            restored, _, _ = scene_from_document(document)
            self.assertEqual(restored.shapes[0].custom, self.open)
            readable = (*app_files.READABLE_SCENE_VERSIONS, BEZIER_VERSION-1)
            with mock.patch.object(app_files, 'READABLE_SCENE_VERSIONS', readable):
                with self.assertRaisesRegex(ValueError, f'Bézier curves require scene version {BEZIER_VERSION}'):
                    scene_from_document(downgrade(document, BEZIER_VERSION-1))

    def test_old_drawings_unchanged(self):
        points = ((0, 0), (1, 0), (2, 0), (2.5, .5), (3, 0), (4, 0),
                  (4.5, 0), (5, 0), (6, 0), (7, 0), (7.5, 1), (8, 0))
        value = Drawing('Legacy', tuple((i, *p) for i, p in enumerate(points)), ((0, 1),),
                        (Curve('Arc', (2, 3, 4)), Curve('Circle', (5, 6)),
                         Curve('Semicircle', (7, 8)), Curve('Spline', (9, 10, 11, 9))))
        # Expand with the original graph algorithm: all defining nodes except circle centres,
        # and one span per consecutive defining-node pair. Route the resulting plain graph.
        used = {i for e in value.edges for i in e} | {i for c in value.curves
                for i in (c.nodes[1:] if c.kind == 'Circle' else c.nodes)}
        nodes = [n for n in value.nodes if n[0] in used]
        edges = list(value.edges)
        fresh = len(points)
        for curve in value.curves:
            spans = curve_spans(curve.kind, tuple(points[i] for i in curve.nodes), curve.side)
            pairs = ((curve.nodes[1], curve.nodes[1]),) if curve.kind == 'Circle' else zip(curve.nodes, curve.nodes[1:])
            for (a, b), span in zip(pairs, spans):
                previous = a
                for x, y in span[1:-1]:
                    nodes.append((fresh, float(x), float(y)))
                    edges.append((previous, fresh))
                    previous = fresh
                    fresh += 1
                edges.append((previous, b))
        expected = compiled(Drawing('Legacy graph', tuple(nodes), tuple(edges)))
        actual = compiled(value)
        self.assertEqual(len(actual[0]), 208)
        self.assertEqual(len(actual[2]), 287)
        for before, after in zip(expected, actual):
            np.testing.assert_array_equal(before, after)
            self.assertEqual(np.asarray(before).tobytes(), np.asarray(after).tobytes())
        restored = Drawing.read(value.document())
        for before, after in zip(paths(value), paths(restored)):
            self.assertEqual(before.tobytes(), after.tobytes())
        for before, after in zip(actual, compiled(restored)):
            np.testing.assert_array_equal(before, after)


if __name__ == '__main__':
    unittest.main()
