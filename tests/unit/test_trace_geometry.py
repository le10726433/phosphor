"""Video-trace geometry: contours, Canny inner edges and the fixed-topology bake."""
import unittest

import numpy as np

from phosphor.engine.trace_geometry import (
    TraceSettings, bake_frames, contours, frame_mask, frame_strokes, max_points, resample, simplify,
    trace_route, trace_slots,
)
from tests.fixtures.video_frames import moving_shapes, ring, with_line


def shoelace(points):
    x, y = points[:, 0], points[:, 1]
    return .5*abs(float(np.sum(x*np.roll(y, -1) - np.roll(x, -1)*y)))


class TraceGeometryTest(unittest.TestCase):

    def test_contour_square(self):
        mask = np.zeros((40, 40), dtype=bool)
        mask[10:30, 10:30] = True
        found = contours(mask)
        self.assertEqual(len(found), 1)
        self.assertTrue(380. <= shoelace(found[0]) <= 400.)

    def test_contour_two_blobs_and_ring(self):
        mask = np.zeros((40, 40), dtype=bool)
        mask[2:8, 2:8] = True
        mask[20:26, 20:26] = True
        self.assertEqual(len(contours(mask)), 2)
        frame = ring()
        self.assertEqual(len(contours(frame_mask(frame, TraceSettings(fill_holes=False)))), 2)
        self.assertEqual(len(contours(frame_mask(frame, TraceSettings(fill_holes=True)))), 1)

    def test_bake_fixed_topology(self):
        settings = TraceSettings(points=256, max_strokes=2)
        model = bake_frames(moving_shapes(), 30., settings)
        self.assertEqual(len(model.vertices), 256)
        self.assertEqual(model.animation.count, 31)
        self.assertEqual(model.animation.vertex_count, 256)
        self.assertEqual(model.animation.frames.shape, (31, 256, 3))
        self.assertTrue(np.all(model.animation.frames[:, :, 2] == 0.))
        self.assertEqual(len(model.edges), 254 + 2)
        model.validate()

    def test_bake_deterministic(self):
        settings = TraceSettings(points=256, max_strokes=2)
        first = bake_frames(moving_shapes(), 30., settings)
        second = bake_frames(moving_shapes(), 30., settings)
        self.assertEqual(first.animation.data, second.animation.data)
        self.assertEqual(first.edges, second.edges)

    def test_no_crawl(self):
        settings = TraceSettings(points=256, max_strokes=2)
        frames = bake_frames(moving_shapes(), 30., settings).animation.frames
        step = np.linalg.norm(np.diff(frames, axis=0), axis=2).max()
        self.assertLess(step, .06)

    def test_empty_frames_hold(self):
        frames = moving_shapes()
        for index in (10, 11, 12):
            frames[index] = np.zeros_like(frames[index])
        settings = TraceSettings(points=256, max_strokes=2)
        baked = bake_frames(frames, 30., settings).animation.frames
        for index in (10, 11, 12):
            self.assertTrue(np.array_equal(baked[index], baked[9]))

    def test_nothing_traced(self):
        frames = [np.zeros((32, 32), dtype=np.uint8) for _ in range(3)]
        with self.assertRaises(ValueError) as caught:
            bake_frames(frames, 30., TraceSettings())
        self.assertIn('Nothing was traced', str(caught.exception))

    def test_mirror_and_crop(self):
        frames = moving_shapes()
        plain = bake_frames(frames, 30., TraceSettings(points=256, max_strokes=2)).animation.frames
        mirrored = bake_frames(frames, 30., TraceSettings(points=256, max_strokes=2,
                                                         mirror=True)).animation.frames
        self.assertTrue(np.allclose(mirrored[:, :, 0], -plain[:, :, 0], rtol=0., atol=1e-12))
        self.assertTrue(np.allclose(mirrored[:, :, 1], plain[:, :, 1], rtol=0., atol=1e-12))
        settings = TraceSettings(points=128, max_strokes=2, crop=(.5, 0., 1., 1.))
        closed, opened = frame_strokes(frames[0], settings)
        self.assertEqual(len(closed), 1)
        self.assertEqual(opened, [])
        baked = bake_frames(frames, 30., settings)
        self.assertEqual(baked.animation.vertex_count, 128)
        self.assertEqual(len(baked.edges), 128)

    def test_min_length_drops_small(self):
        frame = np.zeros((200, 200), dtype=np.uint8)
        frame[100:102, 100:101] = 255
        frame[100, 101] = 255
        kept, _ = frame_strokes(frame, TraceSettings(points=64, max_strokes=1, min_length=0.))
        dropped, _ = frame_strokes(frame, TraceSettings(points=64, max_strokes=1, min_length=.05))
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(dropped), 0)

    def test_smoothing(self):
        jittered = [np.roll(frame, -1 if index % 2 == 0 else 1, axis=1)
                    for index, frame in enumerate(moving_shapes())]
        rough = bake_frames(jittered, 30., TraceSettings(points=256, max_strokes=2,
                                                         smoothing=0.)).animation.frames
        smooth = bake_frames(jittered, 30., TraceSettings(points=256, max_strokes=2,
                                                          smoothing=.5)).animation.frames
        rough_step = np.linalg.norm(np.diff(rough, axis=0), axis=2).mean()
        smooth_step = np.linalg.norm(np.diff(smooth, axis=0), axis=2).mean()
        self.assertLess(smooth_step, rough_step)

    def test_inner_edges(self):
        frames = [with_line(frame) for frame in moving_shapes(count=3)]
        settings = TraceSettings(points=256, mode='Both', max_strokes=4, min_length=0.)
        baked = bake_frames(frames, 30., settings)
        self.assertLess(len(baked.edges), baked.animation.vertex_count)
        open_only = TraceSettings(points=128, mode='Inner edges', max_strokes=2)
        with self.assertRaises(ValueError) as caught:
            bake_frames(moving_shapes(count=3), 30., open_only)
        self.assertIn('Nothing was traced', str(caught.exception))

    def test_resample(self):
        square = np.array([[0., 0.], [10., 0.], [10., 10.], [0., 10.]])
        sampled = resample(square, 8, True)
        self.assertTrue(np.array_equal(sampled[0], square[0]))
        steps = (sampled-np.roll(sampled, -1, axis=0))
        lengths = np.linalg.norm(steps, axis=1)
        self.assertTrue(np.allclose(lengths, lengths[0], atol=1e-9))
        line = np.array([[0., 0.], [3., 0.], [10., 0.]])
        opened = resample(line, 5, False)
        self.assertTrue(np.array_equal(opened[0], line[0]))
        self.assertTrue(np.array_equal(opened[-1], line[-1]))

    def test_simplify(self):
        line = np.column_stack((np.arange(50, dtype=float), np.zeros(50)))
        simplified = simplify(line, .5, False)
        self.assertEqual(len(simplified), 2)
        self.assertTrue(np.array_equal(simplified[0], line[0]))
        self.assertTrue(np.array_equal(simplified[-1], line[-1]))
        self.assertTrue(np.array_equal(simplify(line, 0, False), line))

    def test_trace_route_slot_order(self):
        """Slots are drawn in vertex order, each closed loop once, joined leave -> next first."""
        model = bake_frames(moving_shapes(), 30., TraceSettings(points=256, max_strokes=2))
        slots = trace_slots(model)
        self.assertEqual(len(slots), 2)
        self.assertTrue(all(closed for _, _, closed in slots))
        (a0, b0, _), (a1, b1, _) = slots
        self.assertEqual((a0, b1 + 1), (0, 256))
        points, edges, route, connectors = trace_route(model)
        expected = [*range(a0, b0 + 1), a0, *range(a1, b1 + 1), a1, a0]
        self.assertEqual(route.tolist(), expected)
        self.assertEqual(connectors.tolist(), [[a0, a1], [a1, a0]])
        self.assertEqual(len(edges), len(model.edges) + 2)
        self.assertIs(trace_route(model), trace_route(model))  # Cached per model.

    def test_empty_slot_collapses_where_the_beam_leaves(self):
        """A slot empty in a frame sits on the previous closed slot's first point (no travel)."""
        frames = moving_shapes()
        for k in range(15, 31):  # Remove the square from the second half.
            frames[k][:, 60:] = 0
        model = bake_frames(frames, 30., TraceSettings(points=256, max_strokes=2))
        (a0, b0, _), (a1, b1, _) = trace_slots(model)
        late = model.animation.frames[25]
        square_slot = a1 if np.ptp(model.animation.frames[0][a1:b1 + 1, 0]) < .5 else a0
        self.assertEqual(square_slot, a1)  # The disc is the longer stroke: slot 0.
        np.testing.assert_array_equal(late[a1:b1 + 1], np.repeat(late[a0:a0 + 1], b1 - a1 + 1, axis=0))

    def test_point_budget_by_length(self):
        self.assertEqual(max_points(1801), 16 * 1024 * 1024 // (6 * 1801))
        self.assertLess(max_points(1801), 1600)
        self.assertEqual(max_points(31), 4000)
        with self.assertRaisesRegex(ValueError, 'at most'):
            bake_frames(moving_shapes(count=3) * 700, 30., TraceSettings(points=2000, max_strokes=2))


if __name__ == '__main__':
    unittest.main()
