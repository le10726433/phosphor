"""Four-pose hiding is deterministic, bounded and safe for realtime playback."""
import math
import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from phosphor.engine import signal_engine as se, occlusion as oc, noise_loops
from phosphor.engine import plan_lookahead as la
from phosphor.engine.composition import Clip, Project, Note
from phosphor.engine.scene_path import TRAVEL_MODES
from phosphor.engine.transforms import Param, NoiseOptions, POINTIFY
from tests.unit.test_hidden_lines_planner import cube, step, plan
from tests.unit.test_hidden_line_borrow import realtime
from tests.unit import test_plan_lookahead as lookahead_tests

RATE = lookahead_tests.RATE


def spinning(**kwargs):
    return replace(cube(hidden_change='Fade', **kwargs),
                   transforms=(step('Rotate', x=25), step('Spin', y=.5)))


class HiddenFadeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not oc.ensure_compiled(60): raise unittest.SkipTest('occlusion compiler unavailable')

    def setUp(self):
        noise_loops.set_realtime(False)
        se.scene_plan.cache_clear(); oc.cache_clear(); oc.begin_playback()
        self.shape = spinning()

    def tearDown(self):
        noise_loops.set_realtime(False); se.plan_memo_clear()

    def equal(self, a, b):
        self.assertEqual(len(a), 7); self.assertEqual(len(b), 7)
        for x, y in zip(a, b):
            if isinstance(x, np.ndarray): np.testing.assert_array_equal(x, y)
            else: self.assertEqual(x, y)

    def machine(self, **kwargs):
        return se.Settings(sample_rate=RATE, shapes=(self.shape,), **kwargs)

    def test_static_fade_equals_instant(self):
        shape = cube(hidden_change='Fade')
        for frame in range(6):
            self.equal(plan(shape, frame=frame), plan(replace(shape, hidden_change='Instant'), frame=frame))

    def test_frame_zero_has_no_fade_in(self):
        self.equal(plan(self.shape), plan(replace(self.shape, hidden_change='Instant')))

    def test_weights_are_quarters(self):
        seen = set()
        for frame in range(60):
            result, source = se.inspect_plan(frame, 60., (self.shape,), 'No changes', 8.)
            length = np.linalg.norm(np.diff(result[0] + result[1], axis=0), axis=1)
            # Subtracting cumulative lengths loses relative precision on tiny cuts.
            inside = ~source.travel & (length > .01)
            shares = np.diff(result[2])[inside] / length[inside]
            np.testing.assert_allclose(shares, np.round(shares * 4)/4, atol=1e-12, rtol=0)
            self.assertTrue(np.all((shares >= -1e-12) & (shares <= 1+1e-12)))
            seen.update(np.round(shares * 4).astype(int))
        self.assertTrue({1, 2, 3}.issubset(seen))

    def test_no_memory(self):
        for frame in (1, 7, 24):
            se.scene_plan.cache_clear(); cold = plan(self.shape, frame=frame)
            for other in (frame-1, frame+10):
                se.scene_plan.cache_clear(); plan(self.shape, frame=other)
                self.equal(cold, plan(self.shape, frame=frame))

    # Reuse the sample-by-sample horizon assertion, including its miss counters.
    horizon = lookahead_tests.LookaheadTests.horizon

    def test_realtime_without_misses_equals_export(self):
        machine = self.machine()
        self.horizon(machine=machine)
        project = Project(notes=(Note(0., 8., 60),), clips=(Clip(0., 8., machine, 'drawing'),),
                          loop=True, loop_start=0., loop_end=2.)
        self.horizon(machine=machine, project=project, start=.95)
        project = replace(project, loop=False, clips=(Clip(0., 2., machine, 'drawing'),
                                                     Clip(2., 4., machine, 'drawing')))
        self.horizon(machine=machine, project=project, start=.95)

    def test_lookahead_passes_stay_out_of_the_mean(self):
        worker = la.Lookahead(); clock = [0.]; worker._clock = lambda: clock[0]
        def prepare(*args): clock[0] += .05
        def build(*args): clock[0] += .002; return True
        note = la.Note((self.machine(), 'drawing'), None, RATE, 0., 0)
        with patch.object(se, 'fade_prepare', side_effect=prepare), patch.object(la, 'build', side_effect=build):
            worker._fill(note, math.ceil(la.HORIZON * RATE))
        self.assertAlmostEqual(worker._build_seconds, .002)

    def test_missing_frame_is_never_stored(self):
        machine = self.machine()
        # Warm exact visibility, then empty only the plan and Fade stores.
        se.frame_plan(machine, 5); se.scene_plan.cache_clear()
        original = se._scene_plan
        def checked(*args, **kwargs):
            self.assertFalse(kwargs.get('fade_pass', False))
            return original(*args, **kwargs)
        before = oc.borrows()
        with patch.object(se, '_scene_plan', side_effect=checked), realtime():
            a = se.frame_plan(machine, 5); b = se.frame_plan(machine, 5)
        self.assertIs(a, b); self.assertGreater(oc.borrows(), before)
        self.assertEqual(se.scene_plan.cache_info().currsize, 0)
        self.assertEqual(tuple(k[0] for k in se.fade_store_keys()), (5,))

    def test_borrowed_frame_is_never_stored(self):
        machine = self.machine()
        with oc.feeding(): se.frame_plan(machine, 0)
        se.scene_plan.cache_clear()
        before = oc.borrows()
        with realtime(): se.frame_plan(machine, 5)
        self.assertGreater(oc.borrows(), before)
        self.assertEqual(se.fade_store_info()['entries'], 0)

    def test_wobble_fallback_is_never_stored(self):
        wobble = replace(step('Noise', intensity=.3), noise=NoiseOptions(rate='Wobble'))
        shape = replace(self.shape, transforms=(*self.shape.transforms, wobble, step('Fourier')))
        machine = replace(self.machine(), shapes=(shape,))
        before = noise_loops.misses()
        with patch.object(noise_loops, 'get', return_value=None), realtime():
            se.frame_plan(machine, 10)
        self.assertGreater(noise_loops.misses(), before)
        self.assertNotIn(10, [key[0] for key in se.fade_store_keys()])
        self.assertEqual(se.scene_plan.cache_info().currsize, 0)
        actual = se.frame_plan(machine, 11)
        se.scene_plan.cache_clear()
        self.equal(actual, se.frame_plan(machine, 11))

    def test_instant_after_all(self):
        partial = replace(self.shape, path_trace=Param(.6))
        self.equal(plan(partial, frame=9), plan(replace(partial, hidden_change='Instant'), frame=9))
        args = (9, 60., (self.shape,), 'No changes', 8.)
        a = se.scene_plan(*args, switches=((.5, None),))
        b = se.scene_plan(9, 60., (replace(self.shape, hidden_change='Instant'),), 'No changes', 8., switches=((.5, None),))
        self.equal(a, b)
        # Earlier poses with different tested edges do not count.
        real_get = se._fade_get
        def changed(key, touch=True):
            entry = real_get(key, touch)
            if entry is not None and entry is not se._fade_missing:
                return (entry[0] + 1000, entry[1])
            return entry
        for at in range(6, 9): plan(self.shape, frame=at)
        with patch.object(se, '_fade_get', side_effect=changed): a = plan(self.shape, frame=9)
        self.equal(a, plan(replace(self.shape, hidden_change='Instant'), frame=9))

    def test_untouched_object_keeps_fading_in_key_plans(self):
        shapes = (self.shape, replace(self.shape, position_x=.5))
        for frame in range(8):
            se.scene_plan(frame, 60., shapes, 'No changes', 8.)
            with patch.object(oc, 'visibility', wraps=oc.visibility) as visibility:
                se.scene_plan(frame, 60., shapes, 'No changes', 8., switches=((.5, None), (1., None)))
            self.assertEqual(visibility.call_count, 2)

    def test_all_hidden_fades_out_and_back(self):
        def visibility(v, occ, faces, tested, camera, owner):
            keys = np.sort(oc._keys(tested[:, 0], tested[:, 1]))
            if hidden[0]:
                return oc.Splits(keys, np.zeros(len(keys)+1, dtype=int), np.empty(0),
                                 np.ones(len(keys), dtype=bool), oc.GRID)
            return oc.Splits(np.empty(0, dtype=np.int64), np.zeros(1, dtype=int), np.empty(0),
                             np.empty(0, dtype=bool), oc.GRID)
        # Identical geometry makes total timing an exact measure of the time shares.
        shape = cube(hidden_change='Fade'); hidden = [False]
        with patch.object(oc, 'visibility', side_effect=visibility):
            baseline = plan(shape, frame=0)[2][-1]
            values = []
            for frame in range(1, 9):
                hidden[0] = frame < 5
                result = plan(shape, frame=frame)
                values.append(0. if len(result[0]) == 2 else result[2][-1]/baseline)
        np.testing.assert_allclose(values, [.75, .5, .25, 0, .25, .5, .75, 1], atol=1e-12)

    def test_inspector_leaves_the_store(self):
        plan(self.shape, frame=9)
        for frame in (9, 25):
            keys = se.fade_store_keys()
            inspected, _ = se.inspect_plan(frame, 60., (self.shape,), 'No changes', 8.)
            self.assertEqual(keys, se.fade_store_keys())
            self.equal(inspected, plan(self.shape, frame=frame))

    def test_inspector_runs_each_pass_once(self):
        original = se._scene_plan
        shapes = (self.shape, replace(self.shape, position_x=.5))
        for frame, earlier in ((1, [0]), (0, []), (5, [4, 3, 2])):
            with self.subTest(frame=frame):
                se.scene_plan.cache_clear(); passes = []
                def counted(*args, **kwargs):
                    if kwargs.get('fade_pass', False): passes.append(args[0])
                    return original(*args, **kwargs)
                with patch.object(se, '_scene_plan', side_effect=counted):
                    se.inspect_plan(frame, 60., shapes, 'No changes', 8.)
                self.assertEqual(passes, earlier)
                self.assertEqual(se.fade_store_keys(), ())

    def test_frame_zero_realtime_borrow_counted_once(self):
        machine = self.machine()
        # Same owner and tested edges, but only a different pose is cached.
        with oc.feeding(): se.frame_plan(machine, 5)
        se.scene_plan.cache_clear()
        real = oc.visibility; visibility_borrows = []
        def counted(*args, **kwargs):
            before = oc.borrows()
            result = real(*args, **kwargs)
            visibility_borrows.append(oc.borrows() - before)
            return result
        before = oc.borrows()
        with patch.object(oc, 'visibility', side_effect=counted), \
                patch.object(se, '_fade_get', side_effect=AssertionError('frame zero lookup')), realtime():
            se.frame_plan(machine, 0)
        self.assertEqual(visibility_borrows, [1])
        self.assertEqual(oc.borrows() - before, sum(visibility_borrows))
        self.assertEqual(se.fade_store_keys(), ())

    def test_realtime_missing_frame_counted_once(self):
        machine = replace(self.machine(), shapes=(self.shape, replace(self.shape, position_x=.5)))
        se.frame_plan(machine, 1); se.scene_plan.cache_clear()
        before = oc.borrows()
        with realtime(): se.frame_plan(machine, 1)
        self.assertEqual(oc.borrows() - before, 1)

    def test_store_bounded_and_cleared(self):
        with patch.object(se, 'FADE_STORE_ENTRIES', 3):
            for frame in range(12):
                plan(self.shape, frame=frame)
                self.assertLessEqual(se.fade_store_info()['entries'], 3)
                self.assertLessEqual(se.fade_store_info()['bytes'], se.FADE_STORE_BYTES)
        se.scene_plan.cache_clear()
        self.assertEqual(se.fade_store_info(), dict(entries=0, bytes=0))
        plan(replace(self.shape, hidden_change='Instant'))
        self.assertEqual(se.fade_store_keys(), ())

    def test_features_with_fade(self):
        variants = [self.shape]
        for rate in ('Sample', 'Wobble'):
            noise = replace(step('Noise'), noise=NoiseOptions(rate=rate))
            variants.append(replace(self.shape, transforms=(*self.shape.transforms, noise)))
        for kind in (POINTIFY, 'Gridify'):
            variants.append(replace(self.shape, transforms=(*self.shape.transforms, step(kind))))
        for shape in variants:
            for mode in TRAVEL_MODES:
                machine = replace(self.machine(corner_dwell_us=20), shapes=(shape,),
                                  shape_redraw_count=3, travel_mode=mode)
                result = se.frame_plan(machine, 12)
                self.assertTrue(all(np.isfinite(x).all() for x in result[:3]))
                self.assertTrue(np.isfinite(se.render(12/60 + np.arange(200)/RATE, machine)[0]).all())
        _, source = se.inspect_plan(12, 60., (self.shape,), 'No changes', 8.)
        result = plan(self.shape, frame=12)
        lengths = np.linalg.norm(np.diff(result[0]+result[1], axis=0), axis=1)
        fading = (np.diff(result[2]) > 0) & (np.diff(result[2]) < lengths-1e-10) & ~source.travel
        self.assertTrue(fading.any()); self.assertFalse(source.hidden[fading].any())

    def test_instant_unchanged(self):
        shape = replace(self.shape, hidden_change='Instant')
        expected = [plan(shape, frame=f) for f in range(6)]
        se.scene_plan.cache_clear()
        with patch.object(oc, 'fade_splits', side_effect=AssertionError('Instant merged')):
            for frame, result in enumerate(expected): self.equal(result, plan(shape, frame=frame))
        self.assertEqual(se.fade_store_keys(), ())


if __name__ == '__main__': unittest.main()
