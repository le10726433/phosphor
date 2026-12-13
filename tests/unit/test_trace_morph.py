"""VT4 correspondence, circular spacing and smoothing within filled runs."""
from dataclasses import replace
import unittest
from unittest import mock

import numpy as np
from scipy import ndimage

from phosphor.engine import trace_geometry as geometry
from phosphor.engine.model_animation import ModelAnimation
from phosphor.engine.trace_geometry import TraceSettings, bake_frames, trace_slots
from tests.fixtures.video_frames import moving_shapes


def raw_bake(frames, settings):
    """Capture bake coordinates before ModelAnimation's lossy 16-bit encoding."""
    with mock.patch.object(ModelAnimation, 'from_frames', wraps=ModelAnimation.from_frames) as encode:
        model = bake_frames(frames, 30., settings)
    return model, encode.call_args.args[0].copy()


def stroke_bake(strokes, settings):
    """Bake exact synthetic contours without rasterization or simplification noise."""
    frames = [np.zeros((96, 96), dtype=np.uint8) for _ in strokes]
    with mock.patch.object(geometry, 'frame_strokes', side_effect=strokes):
        return raw_bake(frames, settings)


def deformations():
    """A disc changing abruptly to a peanut, an ellipse, then the disc again."""
    angle = np.linspace(0., 2.*np.pi, 160, endpoint=False)
    result = []
    for horizontal, vertical, pinch in ((18., 18., 0.), (18., 18., .7),
                                        (30., 8., 0.), (18., 18., 0.)):
        radius = 1.+pinch*np.cos(2.*angle)
        points = np.column_stack((48.+horizontal*radius*np.cos(angle),
                                  48.+vertical*radius*np.sin(angle)))
        result.append(([points], []))
    return result


def arc_positions(points, source):
    """Project samples onto source segments and return their circular arc positions."""
    vectors = np.roll(source, -1, axis=0)-source
    squared = np.sum(vectors*vectors, axis=1)
    relative = points[:, None, :]-source
    fraction = np.clip(np.einsum('ijk,jk->ij', relative, vectors)/squared, 0., 1.)
    residual = relative-fraction[:, :, None]*vectors
    distance = np.sum(residual*residual, axis=2)
    index = distance.argmin(axis=1)
    lengths = np.sqrt(squared)
    cumulative = np.concatenate(([0.], np.cumsum(lengths)))
    rows = np.arange(len(points))
    np.testing.assert_allclose(distance[rows, index], 0., atol=1e-24)
    return cumulative[index]+fraction[rows, index]*lengths[index], cumulative[-1]


class TraceMorphTest(unittest.TestCase):

    def test_good_correspondence_is_vt1(self):
        settings = TraceSettings(points=256, max_strokes=2)
        frames = moving_shapes()
        plain_model, plain = raw_bake(frames, settings)
        with mock.patch.object(geometry, '_morph_weight', return_value=0.):
            vt1_model, vt1 = raw_bake(frames, settings)
        self.assertTrue(np.array_equal(plain, vt1))
        self.assertEqual(plain_model.animation.data, vt1_model.animation.data)
        _, smooth = raw_bake(frames, replace(settings, smoothing=.5))
        reference = np.clip(ndimage.gaussian_filter1d(plain[:, :, :2], 2., axis=0,
                                                      mode='nearest'), -1., 1.)
        self.assertTrue(np.array_equal(smooth[:, :, :2], reference))

    def test_resample_moves_across_not_along(self):
        strokes = deformations()
        settings = TraceSettings(points=256, max_strokes=1)
        _, warped = stroke_bake(strokes, settings)
        with mock.patch.object(geometry, '_morph_weight', return_value=0.):
            _, uniform = stroke_bake(strokes, settings)
        q, _ = geometry._correspondence(uniform[1, :, :2], uniform[0, :, :2], 4./96.)
        self.assertGreater(q, .3)
        tangent = np.roll(uniform[1, :, :2], -1, axis=0)-np.roll(uniform[1, :, :2], 1, axis=0)
        tangent /= np.linalg.norm(tangent, axis=1)[:, None]
        uniform_motion = np.abs(np.sum((uniform[1, :, :2]-uniform[0, :, :2])*tangent, axis=1))
        warped_motion = np.abs(np.sum((warped[1, :, :2]-warped[0, :, :2])*tangent, axis=1))
        self.assertLess(warped_motion.mean(), uniform_motion.mean()*.8)
        for index, (closed, _) in enumerate(strokes):
            source = geometry._output_points(closed[0], 96, 96)
            if geometry._signed_area(source) < 0.:
                source = source[::-1]
            positions, length = arc_positions(warped[index, :, :2], source)
            gaps = (np.roll(positions, -1)-positions) % length
            self.assertTrue(np.all(gaps > 0.))
            self.assertAlmostEqual(gaps.sum(), length)  # Exactly one trip around the loop.

    def test_spacing_kept(self):
        strokes = deformations()
        _, frames = stroke_bake(strokes, TraceSettings(points=256, max_strokes=1))
        for index, (closed, _) in enumerate(strokes):
            source = geometry._output_points(closed[0], 96, 96)[::-1]
            positions, length = arc_positions(frames[index, :, :2], source)
            gaps = (np.roll(positions, -1)-positions) % length
            self.assertGreaterEqual(gaps.min(), .25*length/len(positions)*.99)

    def test_smoothing_stops_at_break(self):
        rows, columns = np.ogrid[:96, :96]
        first = np.zeros((96, 96), dtype=np.uint8)
        first[(columns-20.)**2+(rows-48.)**2 <= 12.**2] = 255
        second = np.zeros_like(first)
        second[15:81, 69:81] = 255
        settings = TraceSettings(points=128, max_strokes=1, smoothing=1.)
        _, joined = raw_bake([first]*15+[second]*15, settings)
        _, before = raw_bake([first]*15, settings)
        _, rough = raw_bake([first]*15+[second]*15, replace(settings, smoothing=0.))
        self.assertTrue(np.array_equal(joined[:15], before))
        # After the cut the warped correspondence relaxes, entirely within the second run.
        after = ndimage.gaussian_filter1d(rough[15:, :, :2], 4., axis=0, mode='nearest')
        self.assertTrue(np.array_equal(joined[15:, :, :2], np.clip(after, -1., 1.)))

    def test_refill_starts_fresh_and_anchors_after_smoothing(self):
        frames = moving_shapes()
        for index in range(10, 20):
            frames[index][:, 60:] = 0
        settings = TraceSettings(points=256, max_strokes=2)
        model, rough = raw_bake(frames, settings)
        (a0, _, _), (a1, b1, _) = trace_slots(model)
        closed, _ = geometry.frame_strokes(frames[20], settings)
        source = geometry._output_points(geometry.resample(closed[1], b1-a1+1, True), 96, 64)
        if geometry._signed_area(source) < 0.:
            source = source[::-1]
        nearest = np.argmin(np.sum((source-rough[20, a0, :2])**2, axis=1))
        self.assertTrue(np.array_equal(rough[20, a1, :2], source[nearest]))
        for mirror in (False, True):
            _, smooth = raw_bake(frames, replace(settings, smoothing=1., mirror=mirror))
            for index in range(10, 20):
                self.assertTrue(np.array_equal(smooth[index, a1:b1+1],
                                               np.tile(smooth[index, a0], (b1-a1+1, 1))))
            # Smoothing each side of the gap separately keeps the anchor from becoming a stroke.
            _, first_run = raw_bake(frames[:10], replace(settings, smoothing=1., mirror=mirror))
            np.testing.assert_array_equal(smooth[:10, a1:b1+1], first_run[:, a1:b1+1])

    def test_deterministic(self):
        strokes = deformations()
        strokes += [([strokes[-1][0][0]+np.array([35., 0.])], [])]*3
        settings = TraceSettings(points=256, max_strokes=1, smoothing=.5)
        first, a = stroke_bake(strokes, settings)
        second, b = stroke_bake(strokes, settings)
        self.assertTrue(np.array_equal(a, b))
        self.assertTrue(np.array_equal(first.animation.frames, second.animation.frames))
        self.assertEqual(first.animation.data, second.animation.data)

    def test_warp_direction_shift_and_window(self):
        source = np.array([[-.8, -.5], [.7, -.5], [.7, .6], [-.8, .6]])
        count = 128
        for reverse in (False, True):
            uniform = geometry.resample(source, count, True)
            if reverse:
                uniform = uniform[::-1]
            for shift in (0, 37, count-1):
                aligned = np.roll(uniform, -shift, axis=0)
                # A zero projection displacement must reproduce even reversed and shifted samples.
                warped = geometry._warp_closed(source, aligned, shift, reverse, .5)
                np.testing.assert_allclose(warped, aligned, atol=2e-15)
                # A small blend avoids spacing correction and exposes the exact L/8 search limit.
                previous = np.roll(aligned, count//2, axis=0)
                warped = geometry._warp_closed(source, previous, shift, reverse, .01)
                oriented = source if not reverse else source[::-1]
                positions, length = arc_positions(warped, oriented)
                initial, _ = arc_positions(aligned, oriented)
                displacement = (positions-initial+length/2.) % length-length/2.
                self.assertLessEqual(np.max(np.abs(displacement)), length/800.+1e-14)
                # A strong blend needs circular gap correction, including the seam.
                warped = geometry._warp_closed(source, previous, shift, reverse, .5)
                positions, _ = arc_positions(warped, oriented)
                gaps = (np.roll(positions, -1)-positions) % length
                self.assertGreaterEqual(gaps.min(), .25*length/count*.99)
                self.assertAlmostEqual(gaps.sum(), length)

    def test_open_refill_uses_arrival_and_empty_chain(self):
        # The only closed stroke appears mid-bake, leaving leading empty slot 0 beforehand.
        closed = np.array([[10., 10.], [30., 10.], [30., 30.], [10., 30.]])
        line = np.array([[70., 50.], [50., 20.]])
        other = np.array([[75., 70.], [55., 75.]])
        strokes = [([], [line, other]), ([closed], [line, other]), ([closed], []),
                   ([closed], []), ([closed], [line, other])]
        model, rough = stroke_bake(strokes, TraceSettings(points=192, max_strokes=3))
        (a0, b0, _), (a1, b1, _), (a2, b2, _) = trace_slots(model)
        self.assertTrue(np.array_equal(rough[0, a0:b0+1], np.tile(rough[0, a1], (b0-a0+1, 1))))
        for start, end, arrival in ((a1, b1, a0), (a2, b2, b1)):
            distances = np.sum((rough[4, [start, end], :2]-rough[4, arrival, :2])**2, axis=1)
            self.assertLessEqual(distances[0], distances[1])
        _, smooth = stroke_bake(strokes, TraceSettings(points=192, max_strokes=3, smoothing=1.))
        for index in (2, 3):
            self.assertTrue(np.array_equal(smooth[index, a1:b2+1],
                                           np.tile(smooth[index, a0], (b2-a1+1, 1))))


if __name__ == '__main__':
    unittest.main()
