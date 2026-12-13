"""Fourier topology transform: exact values, vertex counts and cache calls (never timings)."""
from tests.unit.scene_versions import downgrade
import unittest
from unittest import mock

import numpy as np

from phosphor.engine import transforms
from phosphor.engine import transforms as tr
from phosphor.engine.custom_shape import CUSTOM_OBJECT
from phosphor.engine.model_object import MODEL_OBJECT, model_from_obj
from phosphor.engine.signal_engine import (Shape, parametric_graph, scene_plan, shape_connectors,
                                           shape_geometry)
from phosphor.engine.svg_import import drawing_from_svg
from phosphor.engine.transforms import (
    FOURIER, FOURIER_BINS, FOURIER_FIT, FOURIER_MAX_POINTS, NOISE, SCALE, SPIN, SUBDIVIDE,
    Param, Transform, apply_topology_stack, connector_steps, fourier_cache_clear, fourier_cache_info,
    fourier_fit, fourier_rebuild, fourier_sizes, fourier_sizing_harmonics, new_transform,
)
from tests.fixtures.dense_mesh import dense_mesh_obj


EMPTY = np.empty((0, 2), dtype=np.int64)


def fourier(harmonics=8., whole=0., expression=''):
    return Transform(FOURIER, (Param(harmonics, expression), Param(whole)))


def circle(n=256, centre=(3., -2., 0.)):
    angle = np.arange(n) / n * 2 * np.pi
    return np.column_stack((centre[0] + np.cos(angle), centre[1] + np.sin(angle), np.full(n, centre[2])))


def closed_route(n):
    return np.r_[np.arange(n), 0]


def stroke_runs(points, route, connectors, whole=False):
    """The maximal drawn runs of the (rotated) route, counted with a plain Python loop."""
    route = np.asarray(route, dtype=np.int64)
    jumps = np.zeros(len(route) - 1, dtype=bool) if whole else connector_steps(route, connectors)
    if not whole and route[0] == route[-1] and jumps.any() and (~jumps).any():
        body = route[:-1]
        c = next(i for i in range(len(jumps)) if jumps[i - 1] and not jumps[i])
        route = np.r_[np.roll(body, -c), body[c]]
        jumps = np.roll(jumps, -c)
    runs, start = [], None
    for i, jump in enumerate(jumps):
        if jump and start is not None:
            runs.append((start, i)); start = None
        elif not jump and start is None:
            start = i
    if start is not None:
        runs.append((start, len(jumps)))
    return route, runs


def prepare_fit(points, closed):
    """Resample one stroke at 256 uniform arc-length samples and keep its lowest 65 harmonics."""
    points = np.asarray(points, dtype=float)
    distance = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    phase = np.arange(FOURIER_FIT) / FOURIER_FIT
    frac = phase if closed else 1. - np.abs(2. * phase - 1.)
    query = frac * distance[-1]
    samples = np.column_stack([np.interp(query, distance, points[:, axis]) for axis in range(3)])
    return np.fft.rfft(samples, axis=0)[:FOURIER_BINS]


def series_reference(fit, row, n, closed, harmonics):
    """The direct Fourier sum rebuilt by fourier_rebuild, without any Nyquist bin."""
    m = n if closed else 2 * n
    kept = min(FOURIER_BINS, m // 2)
    k_max = min(64, kept - 1)
    floor = int(np.floor(harmonics))
    weights = np.ones(FOURIER_BINS)
    if floor + 1 < FOURIER_BINS:
        weights[floor + 1] = harmonics - floor
    coefficients = fit.bins[row, :k_max + 1] * weights[:k_max + 1, None]
    count = n if closed else n + 1
    phase = np.arange(count) / m
    result = coefficients[0].real.copy()
    if k_max:
        harmonic = np.arange(1, k_max + 1)
        turn = np.exp(2j * np.pi * np.outer(harmonic, phase))
        result = result + 2. * np.sum((coefficients[1:, None, :] * turn[:, :, None]).real, axis=0)
    return result / FOURIER_FIT


def shape_route(shape):
    points, edges, route = shape_geometry(shape)
    connectors = shape_connectors(shape)
    return points, edges, route, connectors[0] if connectors else EMPTY


def assert_read_only(test, value):
    if isinstance(value, np.ndarray):
        test.assertFalse(value.flags.writeable)
    elif isinstance(value, (tuple, list)):
        for item in value:
            assert_read_only(test, item)


class SizingTests(unittest.TestCase):
    def test_harmonics_from_static_lane_and_expression(self):
        self.assertEqual(fourier_sizing_harmonics(Param(7.2)), 8)
        curve = Param(10., points=((0., 1., 'curve', 1.5, 1.5),))
        self.assertEqual(fourier_sizing_harmonics(curve), 15)
        self.assertEqual(fourier_sizing_harmonics(Param(10., 'x')), 64)
        self.assertEqual(fourier_sizing_harmonics(Param(0.1)), 1)
        self.assertEqual(fourier_sizing_harmonics(Param(100.)), 64)


class FitTests(unittest.TestCase):
    def test_circle_is_one_closed_stroke_per_stroke_and_whole(self):
        points, route = circle(), closed_route(256)
        per = fourier_fit(points, route, EMPTY, False)
        whole = fourier_fit(points, route, EMPTY, True)
        self.assertEqual(len(per.lengths), 1)
        self.assertEqual(len(whole.lengths), 1)
        self.assertTrue(bool(per.closed[0]) and bool(whole.closed[0]))
        self.assertAlmostEqual(float(per.lengths[0]), 2 * np.pi, places=3)

    def test_open_stroke_is_one_stroke_and_closing_step_is_a_connector(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [1., 2., 0.]])
        route, connectors = np.array([0, 1, 2, 3, 0]), np.array([[3, 0]])
        fit = fourier_fit(points, route, connectors, False)
        self.assertEqual(len(fit.lengths), 1)
        self.assertFalse(bool(fit.closed[0]))
        out, out_route, edges, out_conn, _ = fourier_rebuild(fit, fourier_sizes(fit, 8, False), 8.)
        jumps = connector_steps(out_route, out_conn)
        self.assertEqual(int(jumps.sum()), 1)
        self.assertTrue(bool(jumps[-1]))
        self.assertEqual(tuple(int(v) for v in out_conn[0]),
                         (len(out) - 1, 0))
        self.assertEqual(tuple(int(v) for v in edges[-1]), (len(out) - 1, 0))

    def test_dotted_i_keeps_two_strokes_per_stroke_and_merges_whole(self):
        drawing, _ = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 8 L0 3 M0 2 L1 1 L0 0 L-1 1 Z"/></svg>', 'i')
        points, edges, route, connectors = shape_route(Shape(solid=CUSTOM_OBJECT, custom=drawing))
        per = fourier_fit(points, route, connectors, False)
        whole = fourier_fit(points, route, connectors, True)
        self.assertEqual(len(per.lengths), 2)
        self.assertEqual(len(whole.lengths), 1)
        output = fourier_rebuild(whole, fourier_sizes(whole, 8, True), 8.)
        self.assertEqual(output[3].shape, (0, 2))

    def test_text_hi_rotation_merges_h_halves(self):
        points, edges, route, connectors = shape_route(Shape(solid='Text', text='Hi'))
        fit = fourier_fit(points, route, connectors, False)
        _, runs = stroke_runs(points, route, connectors)
        self.assertEqual(len(fit.lengths), 2)
        self.assertEqual(len(fit.lengths), len(runs))
        self.assertTrue((fit.lengths > 0).all())

    def test_dense_model_strokes_match_the_plain_run_count(self):
        model = model_from_obj(dense_mesh_obj(), 'Dense')[0]
        points, edges, route, connectors = shape_route(Shape(solid=MODEL_OBJECT, model=model))
        fit = fourier_fit(points, route, connectors, False)
        _, runs = stroke_runs(points, route, connectors)
        self.assertEqual(len(fit.lengths), len(runs))
        self.assertTrue((fit.lengths > 0).all())

    def test_parametric_style_route_has_one_stroke(self):
        edges, route, connectors = parametric_graph()
        points = circle(len(route) - 1)
        fit = fourier_fit(points, route, connectors, False)
        self.assertEqual(len(fit.lengths), 1)
        self.assertGreater(float(fit.lengths[0]), 0.)

    def test_consecutive_jumps_do_not_make_a_stroke_from_the_middle_vertex(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [2., 0., 0.], [3., 0., 0.], [4., 0., 0.]])
        route, connectors = np.arange(5), np.array([[1, 2], [2, 3]])
        fit = fourier_fit(points, route, connectors, False)
        self.assertEqual(len(fit.lengths), 2)
        self.assertTrue((fit.lengths > 0).all())
        self.assertFalse(np.any(np.all(np.isclose(fit.anchor, points[2]), axis=1)))

    def test_a_stroke_across_the_route_seam_is_fitted_once(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        route, connectors = np.array([1, 2, 3, 0, 1]), np.array([[3, 0]])
        fit = fourier_fit(points, route, connectors, False)
        self.assertEqual(len(fit.lengths), 1)

    def test_zero_length_stroke_is_degenerate(self):
        points = np.array([[1., 2., 3.], [1., 2., 3.]])
        fit = fourier_fit(points, np.array([0, 1]), EMPTY, False)
        self.assertTrue(bool(fit.degenerate[0]))
        self.assertEqual(int(fit.fitted[0]), -1)


class RebuildTests(unittest.TestCase):
    def test_circle_rebuild_lies_on_the_circle_at_one_harmonic(self):
        points, route = circle(), closed_route(256)
        per = fourier_fit(points, route, EMPTY, False)
        output = fourier_rebuild(per, fourier_sizes(per, 1, False), 1.)
        radius = np.linalg.norm(output[0][:, :2] - np.array([3., -2.]), axis=1)
        np.testing.assert_allclose(radius, 1., atol=1e-9)
        np.testing.assert_allclose(output[0][:, 2], 0., atol=1e-9)
        whole = fourier_fit(points, route, EMPTY, True)
        output = fourier_rebuild(whole, fourier_sizes(whole, 1, True), 1.)
        radius = np.linalg.norm(output[0][:, :2] - np.array([3., -2.]), axis=1)
        np.testing.assert_allclose(radius, 1., atol=1e-9)

    def test_square_rebuild_error_falls_with_more_harmonics(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        fit = fourier_fit(points, np.array([0, 1, 2, 3, 0]), EMPTY, False)
        errors = []
        for harmonics in (1, 4, 12):
            sizes = fourier_sizes(fit, harmonics, False)
            output = fourier_rebuild(fit, sizes, float(harmonics))
            query = output[4]
            reference = np.column_stack([np.interp(query, fit.dist, points[fit.route_keep, axis])
                                         for axis in range(3)])
            errors.append(float(np.linalg.norm(output[0] - reference, axis=1).mean()))
        self.assertGreater(errors[0], errors[1])
        self.assertGreater(errors[1], errors[2])
        self.assertLess(errors[2], errors[1] / 4.)

    def test_exact_series_and_no_nyquist_halving(self):
        angle = np.arange(12) / 12 * 2 * np.pi
        points = np.column_stack((np.cos(angle) * (1 + .2 * np.cos(3 * angle)),
                                  np.sin(angle) * (1 + .2 * np.cos(3 * angle)), .1 * np.sin(2 * angle)))
        fit = fourier_fit(points, closed_route(12), EMPTY, False)
        sizes = np.array([8], dtype=np.int64)  # m = 8: bins 4 (Nyquist) must be dropped.
        output = fourier_rebuild(fit, sizes, 64.)
        reference = series_reference(fit, 0, 8, True, 64.)
        np.testing.assert_allclose(output[0], reference, atol=1e-12, rtol=0.)

    def test_fractional_harmonics_is_the_linear_mix(self):
        points, route = circle(64), closed_route(64)
        fit = fourier_fit(points, route, EMPTY, False)
        sizes = fourier_sizes(fit, 9, False)
        eight = fourier_rebuild(fit, sizes, 8.)
        nine = fourier_rebuild(fit, sizes, 9.)
        mixed = fourier_rebuild(fit, sizes, 8.5)
        np.testing.assert_allclose(mixed[0], .5 * (eight[0] + nine[0]), atol=1e-12, rtol=0)
        np.testing.assert_array_equal(mixed[1], eight[1])
        np.testing.assert_array_equal(mixed[2], eight[2])

    def test_batched_bins_equal_a_per_stroke_reference(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 0.],
                           [2., 0., 0.], [2., 1., 0.], [3., 1., 0.]])
        route = np.array([0, 1, 2, 3, 0, 4, 5, 6])
        connectors = np.array([[3, 0], [0, 4]])
        fit = fourier_fit(points, route, connectors, False)
        self.assertEqual(len(fit.lengths), 2)
        closed = prepare_fit(points[[0, 1, 2, 3]], True)
        open_stroke = prepare_fit(points[[4, 5, 6]], False)
        np.testing.assert_allclose(fit.bins[fit.fitted[0]], closed, atol=1e-12, rtol=0)
        np.testing.assert_allclose(fit.bins[fit.fitted[1]], open_stroke, atol=1e-12, rtol=0)

    def test_sizes_are_powers_of_two_and_sum_to_the_budget(self):
        drawing, _ = drawing_from_svg(
            '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 8 L0 3 M0 2 L1 1 L0 0 L-1 1 Z"/></svg>', 'i')
        points, edges, route, connectors = shape_route(Shape(solid=CUSTOM_OBJECT, custom=drawing))
        fit = fourier_fit(points, route, connectors, False)
        for harmonics in (1, 2, 8, 9, 64):
            sizes = fourier_sizes(fit, harmonics, False)
            budget = min(32 * harmonics + 2 * len(points), FOURIER_MAX_POINTS)
            self.assertEqual(sizes.dtype, np.int64)
            self.assertTrue(all(int(value) & (int(value) - 1) == 0 for value in sizes))
            self.assertLessEqual(int(sizes.sum()), budget)

    def test_lane_sweep_keeps_the_same_point_and_route_counts(self):
        points, route = circle(64), closed_route(64)
        lane = Param(8., points=((0., 1., 'linear'), (2., .25, 'linear')))
        self.assertEqual(fourier_sizing_harmonics(lane), 8)
        step = Transform(FOURIER, (lane, Param(0.)))
        counts = set()
        for t in np.linspace(0., 2., 9):
            output = apply_topology_stack(points, route, EMPTY, EMPTY, (step,), float(t))
            counts.add((len(output[0]), len(output[1])))
        self.assertEqual(len(counts), 1)

    def test_budget_errors(self):
        points, route = circle(64), closed_route(64)
        step = fourier()
        with mock.patch.object(transforms, 'MAX_TOPOLOGY_VERTICES', 4):
            with self.assertRaisesRegex(ValueError, 'Fourier exceeds'):
                apply_topology_stack(points, route, EMPTY, EMPTY, (step,), 0.)
        with mock.patch.object(transforms, 'MAX_TOPOLOGY_ROUTE', 4):
            with self.assertRaisesRegex(ValueError, 'Fourier exceeds'):
                apply_topology_stack(points, route, EMPTY, EMPTY, (step,), 0.)


class EndToEndTests(unittest.TestCase):
    def test_non_finite_points_raise(self):
        points = np.array([[0., 0., 0.], [np.nan, 0., 0.]])
        with self.assertRaisesRegex(ValueError, 'finite points'):
            apply_topology_stack(points, np.array([0, 1]), EMPTY, EMPTY, (fourier(),), 0.)

    def test_zero_length_stroke_becomes_one_vertex(self):
        points = np.array([[1., 2., 3.], [1., 2., 3.]])
        output, route, edges, connectors, noise = apply_topology_stack(
            points, np.array([0, 1]), EMPTY, EMPTY, (fourier(),), 0.)
        self.assertEqual(output.shape, (1, 3))
        np.testing.assert_array_equal(output[0], [1., 2., 3.])
        self.assertEqual(route.shape, (1,))
        self.assertEqual(edges.shape, (0, 2))
        self.assertEqual(connectors.shape, (0, 2))
        for array in (route, edges, connectors):
            self.assertEqual(array.dtype, np.int64)

    def test_collapsed_closed_route_stays_a_closed_two_entry_route(self):
        # Review finding (Gemini): a closed route that collapses to one point must still rotate in plan_scene.
        points = np.zeros((3, 3))
        output, route, edges, connectors, _ = apply_topology_stack(
            points, np.array([0, 1, 2, 0]), EMPTY, EMPTY, (fourier(),), 0.)
        self.assertEqual(output.shape, (1, 3))
        np.testing.assert_array_equal(route, [0, 0])
        np.testing.assert_array_equal(edges, [[0, 0]])
        self.assertEqual(connectors.shape, (0, 2))
        blank = Shape(solid='Text', text=' ', transforms=(fourier(),))
        for mode in ('Nearest-shape ordering', 'Retrace existing edges'):
            scene_plan.cache_clear()
            plan = scene_plan(0, 60., (Shape(), blank), mode, 8.)
            self.assertTrue(np.isfinite(plan[0]).all(), mode)

    def test_every_index_array_is_int64(self):
        points, route = circle(64), closed_route(64)
        fit = fourier_fit(points, route, EMPTY, False)
        sizes = fourier_sizes(fit, 8, False)
        output, out_route, edges, connectors, _ = fourier_rebuild(fit, sizes, 8.)
        for array in (fit.route_keep, fit.fitted, sizes, out_route, edges, connectors):
            self.assertEqual(array.dtype, np.int64)
        for array in apply_topology_stack(points, route, EMPTY, EMPTY, (fourier(),), 0.)[1:4]:
            self.assertEqual(array.dtype, np.int64)

    def test_uses_position_fix_keeps_the_result_of_earlier_s_reading_steps(self):
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        route, edges = np.array([0, 1, 2, 3, 0]), np.array([[0, 1], [1, 2], [2, 3], [3, 0]])
        subdivide = Transform(SUBDIVIDE, (Param(2.),))
        reads_x = fourier(8., expression='8 + 0*x')
        reads_s = fourier(8., expression='8 + 0*s')
        first = apply_topology_stack(points, route, edges, EMPTY, (subdivide, reads_x), 0.)
        second = apply_topology_stack(points, route, edges, EMPTY, (subdivide, reads_s), 0.)
        np.testing.assert_array_equal(second[0], first[0])
        np.testing.assert_array_equal(second[1], first[1])
        tail = Transform(SCALE, (Param(1., '1 + 0.1*s'), Param(1.), Param(1.)))
        tailed = apply_topology_stack(points, route, edges, EMPTY, (subdivide, reads_s, tail), 0.)
        self.assertTrue(np.isfinite(tailed[0]).all())
        np.testing.assert_array_equal(tailed[1], first[1])


class RouteSourceTests(unittest.TestCase):
    def test_zero_length_drawn_step_with_sample_noise(self):
        # A repeated vertex inside a stroke is a zero-length step; its noise still follows the output.
        points = np.array([[0., 0., 0.], [1., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]])
        route = np.array([0, 1, 2, 3, 4, 0])
        noise = new_transform(NOISE).with_param('intensity', Param(.3)).with_param('speed', Param(0.))
        output, out_route, _, _, level = apply_topology_stack(points, route, EMPTY, EMPTY, (noise, fourier()), 0.)
        self.assertEqual(level.shape, (len(output),))
        np.testing.assert_allclose(level, .3)

    def test_matrix_route_has_no_phantom_strokes(self):
        from phosphor.engine.matrix_rain import MatrixConfig, matrix_route_at
        points, _, route, connectors = matrix_route_at(MatrixConfig(columns=3, rows=3), 0.)
        fit = fourier_fit(points, route, connectors, False)
        _, runs = stroke_runs(points, route, connectors)
        self.assertEqual(len(fit.lengths), len(runs))
        self.assertGreater(len(runs), 1)

    def test_muted_outline_uses_the_fitted_route(self):
        try:
            from phosphor.editor.qt_app import _outline_geometry
        except ImportError as error:
            self.skipTest(str(error))
        shape = Shape(solid='Text', text='Hi', transforms=(fourier(),))
        points, edges, route, connectors = shape_route(shape)
        fitted = apply_topology_stack(points, route, edges, connectors, shape.transforms, 0.)
        outline, outline_edges = _outline_geometry(0., shape)
        self.assertEqual(len(outline), len(fitted[0]))
        np.testing.assert_array_equal(outline_edges, fitted[2])


class FileTests(unittest.TestCase):
    def test_scene_version_round_trip_and_guards(self):
        from phosphor.engine.signal_engine import Settings
        from phosphor.storage import app_files
        from phosphor.storage.app_files import SCENE_VERSION, scene_document, scene_from_document
        lane = Param(6., points=((0., .5, 'linear'), (8., 1., 'linear')))
        steps = (Transform(FOURIER, (lane, Param(0.))), fourier(3., 1.))
        settings = Settings(shapes=(Shape(solid='Text', text='Hi', transforms=steps),))
        document = scene_document(settings, 'drawing', '')
        self.assertEqual(document['version'], SCENE_VERSION)
        self.assertIn(SCENE_VERSION, app_files.READABLE_SCENE_VERSIONS)
        restored, _, _ = scene_from_document(document)
        self.assertEqual(restored.shapes[0].transforms, steps)
        with self.assertRaisesRegex(ValueError, 'Fourier requires scene version 26'):
            scene_from_document(downgrade(document, 25))
        # An older build (readable versions before this scene's) refuses the whole file with its version message.
        older = tuple(v for v in app_files.READABLE_SCENE_VERSIONS if v < SCENE_VERSION)
        with mock.patch.object(app_files, 'READABLE_SCENE_VERSIONS', older):
            with self.assertRaisesRegex(ValueError, f'This scene is version {SCENE_VERSION}; this build opens version .*{older[-1]} scenes'):
                scene_from_document(document)
        # A Whole route toggle cannot be automated or time varying.
        with self.assertRaises(ValueError):
            tr.validate_transform(Transform(FOURIER, (Param(8.), Param(1., 'x'))))


class CacheTests(unittest.TestCase):
    def test_static_plan_hits_the_output_cache(self):
        step = fourier()
        shape = Shape(solid='Text', text='Hi', transforms=(step,))
        scene_plan.cache_clear(); fourier_cache_clear()
        for frame in range(5):
            scene_plan(frame, 60., (shape,), 'No changes', 8.)
        info = fourier_cache_info()
        self.assertEqual((info['fit_misses'], info['out_misses'], info['out_hits']), (1, 1, 4))
        self.assertEqual(info['fit_hits'], 0)
        self.assertEqual((info['fit_entries'], info['out_entries']), (1, 1))

    def test_spin_before_fourier_does_not_use_the_cache(self):
        step = fourier()
        spin = Transform(SPIN, (Param(0.), Param(0.), Param(1.)))
        shape = Shape(solid='Text', text='Hi', transforms=(spin, step))
        scene_plan.cache_clear(); fourier_cache_clear()
        for frame in range(3):
            scene_plan(frame, 60., (shape,), 'No changes', 8.)
        info = fourier_cache_info()
        self.assertEqual((info['fit_hits'], info['fit_misses'], info['out_hits'], info['out_misses']), (0, 0, 0, 0))
        self.assertEqual((info['fit_entries'], info['out_entries']), (0, 0))

    def test_sample_noise_before_fourier_is_not_part_of_the_key(self):
        intensity = Param(.5, points=((0., .2, 'linear'), (1., 1., 'linear')), clock=(.5, 0.))
        noise = new_transform(NOISE).with_param('intensity', intensity)
        shape = Shape(solid='Text', text='Hi', transforms=(noise, fourier()))
        scene_plan.cache_clear(); fourier_cache_clear()
        plan0 = scene_plan(0, 60., (shape,), 'No changes', 8.)
        plan1 = scene_plan(30, 60., (shape,), 'No changes', 8.)
        info = fourier_cache_info()
        self.assertEqual(info['fit_misses'], 1)
        self.assertEqual(info['out_misses'], 1)
        self.assertEqual(info['out_hits'], 1)
        noise0, noise1 = plan0[4][0], plan1[4][0]
        self.assertFalse(np.array_equal(noise0, noise1))
        points, edges, route, connectors = shape_route(shape)
        uncached0 = apply_topology_stack(points, route, edges, connectors, shape.transforms, 0., tempo=120., source=None)
        uncached1 = apply_topology_stack(points, route, edges, connectors, shape.transforms, .5, tempo=120., source=None)
        np.testing.assert_array_equal(noise0[:len(uncached0[1])], uncached0[4][uncached0[1]])
        np.testing.assert_array_equal(noise1[:len(uncached1[1])], uncached1[4][uncached1[1]])

    def test_cached_arrays_are_read_only(self):
        points, route = circle(64), closed_route(64)
        fourier_cache_clear()
        first = apply_topology_stack(points, route, EMPTY, EMPTY, (fourier(),), 0., source=('probe', 0))
        second = apply_topology_stack(points, route, EMPTY, EMPTY, (fourier(),), 0., source=('probe', 0))
        for value in list(transforms._fourier_fits.values()) + [entry for entry in transforms._fourier_outputs.values()]:
            assert_read_only(self, value)
        for array in second[:4]:
            self.assertFalse(array.flags.writeable)
        np.testing.assert_array_equal(second[0], first[0])


if __name__ == '__main__':
    unittest.main()
