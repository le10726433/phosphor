"""Synthetic motion, cuts and bounded reusable flows."""
import unittest
import threading
from unittest import mock

import cv2
import numpy as np

from phosphor.engine import trace_track as tt


def sequence(count=40):
    rng = np.random.default_rng(8)
    y, x = np.indices((64, 96))
    disc = (x-22)**2 + (y-32)**2 <= 12**2
    texture = rng.integers(70, 240, disc.shape, dtype=np.uint8)
    base = np.where(disc, texture, 20).astype(np.uint8)
    frames, masks = [], []
    for i in range(count):
        # Long sequences reverse at the edges, staying on screen.
        shift = i if count <= 40 else (i % 80 if i % 80 <= 40 else 80-i % 80)
        transform = np.float32([[1, 0, shift], [0, 1, 0]])
        frames.append(cv2.warpAffine(base, transform, (96, 64), borderValue=20))
        masks.append(cv2.warpAffine(disc.astype(np.uint8), transform, (96, 64)).astype(bool))
    return frames, masks


def iou(a, b):
    return np.count_nonzero(a & b) / max(1, np.count_nonzero(a | b))


class TrackingTests(unittest.TestCase):
    def test_flow_compute_releases_lock_and_keeps_concurrent_insert(self):
        cache = tt.FlowCache()
        entered, release, accessed = threading.Event(), threading.Event(), threading.Event()
        results, errors = [], []
        image = np.zeros((4, 4), np.uint8)
        def gray(i):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('decode was not released')
            return image
        def compute():
            try:
                results.append(cache.get_or_compute(0, 1, gray))
            except Exception as error:
                errors.append(error)
        def access():
            try:
                self.assertEqual(cache.nbytes, 0)
                cache.clear()
                results.append(cache.get_or_compute(0, 1, lambda i: image))
            except Exception as error:
                errors.append(error)
            finally:
                accessed.set()
        calls = []
        def flow(a, b):
            calls.append(1)
            return np.full((4, 4, 2), len(calls), np.float32)
        first = threading.Thread(target=compute)
        second = threading.Thread(target=access)
        with mock.patch.object(tt, 'flow', side_effect=flow):
            first.start()
            try:
                self.assertTrue(entered.wait(5))
                second.start()
                self.assertTrue(accessed.wait(5), 'cache access must finish while decode is blocked')
            finally:
                release.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        np.testing.assert_array_equal(results[0], results[1])
        np.testing.assert_array_equal(results[0], 1)
        self.assertEqual(cache.nbytes, 4*4*2*2)

    def run_track(self, frames, masks, a, b, cache=None):
        result = {}
        tt.track_segment(frames.__getitem__, len(frames), a, masks[a] if a is not None else None,
                         b, masks[b] if b is not None else None, cache or tt.FlowCache(),
                         emit=lambda t, m, c: result.update({t: (m.copy(), c)}))
        return result

    def test_motion_determinism_and_reuse(self):
        frames, masks = sequence()
        cache = tt.FlowCache()
        result = self.run_track(frames, masks, 0, None, cache)
        self.assertGreater(iou(result[39][0], masks[39]), .9)
        self.assertTrue(all(c > .5 for m, c in result.values()))
        with mock.patch.object(tt, 'flow', wraps=tt.flow) as calculate:
            again = self.run_track(frames, masks, 0, None, cache)
            self.assertEqual(calculate.call_count, 0)
        fresh = self.run_track(frames, masks, 0, None)
        for i in result:
            np.testing.assert_array_equal(result[i][0], again[i][0])
            np.testing.assert_array_equal(result[i][0], fresh[i][0])
            self.assertEqual(result[i][1], fresh[i][1])
        both = self.run_track(frames, masks, 0, 39, cache)
        self.assertTrue(all(iou(m, masks[i]) > .93 for i, (m, c) in both.items()))
        back = self.run_track(frames, masks, None, 39, cache)
        self.assertGreater(iou(back[0][0], masks[0]), .9)

    def test_cut_and_long_track(self):
        frames, masks = sequence(120)
        result = self.run_track(frames, masks, 0, None)
        self.assertGreater(result[119][1], .5)
        frames, masks = sequence()
        random = np.random.default_rng(9).integers(0, 256, (64, 96), dtype=np.uint8)
        frames[20:] = [random.copy() for _ in frames[20:]]
        masks[39] = masks[20].copy()
        result = self.run_track(frames, masks, 0, None)
        self.assertTrue(all(not result[i][0].any() and result[i][1] == 0 for i in range(20, 40)))
        both = self.run_track(frames, masks, 0, 39)
        self.assertGreater(iou(both[20][0], masks[39]), .99)

    def test_disagreement_empty_and_cancel(self):
        frames, masks = sequence(3)
        masks[2] = np.roll(masks[0], 40, axis=1)
        zero = np.zeros((64, 96, 2), np.float32)
        with mock.patch.object(tt, 'flow', return_value=zero):
            result = self.run_track([frames[0]]*3, masks, 0, 2)
        self.assertGreater(iou(result[1][0], masks[0]), .99)
        self.assertEqual(tt.consistency(zero, zero, np.zeros((64, 96), bool)), 1)
        self.assertTrue((tt.sdf(np.zeros((4, 4), bool)) == 1e6).all())
        self.assertTrue((tt.sdf(np.ones((4, 4), bool)) == -1e6).all())
        with self.assertRaises(tt.TrackCancelled):
            tt.track_segment(frames.__getitem__, 3, 0, masks[0], None, None,
                             tt.FlowCache(), cancel=lambda: True)

    def test_segments_and_budget(self):
        self.assertEqual(tt.segments([], 10), [])
        self.assertEqual(tt.segments([2, 3, 7], 10), [(None, 2), (3, 7), (7, None)])
        self.assertEqual(tt.neighbourhood([0, 4, 9], 4, 10), [(0, 4), (4, 9)])
        self.assertEqual(tt.neighbourhood([0, 9], 4, 10), [(0, 9)])
        frames, _ = sequence(3)
        cache = tt.FlowCache(64*96*4)
        for i, j in [(0, 1), (1, 2), (2, 1)]:
            self.assertEqual(cache.get_or_compute(i, j, frames.__getitem__).dtype, np.float32)
            self.assertLessEqual(cache.nbytes, cache.max_bytes)
        cache.clear()
        self.assertEqual(cache.nbytes, 0)

    def test_grid_scaling(self):
        dis = mock.Mock()
        def calculate(source, target, initial):
            self.assertLessEqual(max(source.shape), tt.GRID)
            return np.ones((*source.shape, 2), np.float32)
        dis.calc.side_effect = calculate
        with mock.patch.object(tt._local, 'dis', dis, create=True):
            result = tt.flow(np.zeros((480, 720), np.uint8), np.zeros((480, 720), np.uint8))
        self.assertEqual(result.shape, (480, 720, 2))
        np.testing.assert_allclose(result, 2)
