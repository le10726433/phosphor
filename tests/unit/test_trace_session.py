"""Session edits, master key preservation and background channels."""
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock
from types import SimpleNamespace

import numpy as np

from phosphor.engine import trace_session as ts, trace_track as tt
from tests.unit.test_trace_track import sequence


class SessionTests(unittest.TestCase):
    def test_smart_track_stops_on_key_edit_before_next_segment(self):
        session = ts.TraceSession(0., 1, 7, 16, 16)
        mask = np.ones((16, 16), bool)
        for i in (0, 3, 6): session.set_key(i, mask)
        self.assertEqual(session.pending_segments(), [(0, 3), (3, 6)])
        entered = []
        class Tracker:
            def track_segment(self, rgb_at, count, a, ma, b, mb, **options):
                if options['cancel'](): raise tt.TrackCancelled()
                entered.append((a, b))
                session.set_key(6, ~mask)
                # The edit happens on the tool worker before the GUI cancels the job.
                if options['cancel'](): raise tt.TrackCancelled()
        start = session.key_serial
        cancel = lambda: False
        with self.assertRaises(tt.TrackCancelled):
            session.track(SimpleNamespace(), tracker=Tracker(),
                          cancel=lambda: cancel() or session.key_serial != start)
        self.assertEqual(entered, [(0, 3)])
        self.assertEqual(session.key_serial, start+1)
        np.testing.assert_array_equal(session.mask_at(6), ~mask)

    def test_clear_tracked_preserves_keys_and_rejects_stale_results(self):
        session = ts.TraceSession(0., 30, 7, 16, 16)
        mask = np.ones((16, 16), bool)
        session.set_key(1, mask); session.set_key(5, mask)
        pending = session.pending_segments()
        generations = {s: session._generations.get(s, 0) for s in pending}
        class Tracker:
            def track_segment(self, rgb_at, count, a, ma, b, mb, **options):
                for i in range(0 if a is None else a+1, count if b is None else b):
                    options['emit'](i, mask, 1.)
        session.track(SimpleNamespace(), tracker=Tracker())
        self.assertEqual(session.pending_segments(), [])
        version = session.version
        session.clear_tracked()
        self.assertEqual(session.version, version+1)
        self.assertEqual(set(session.key_frames()), {1, 5})
        self.assertEqual(session.masks, {})
        self.assertTrue(np.isnan(session.confidence).all())
        self.assertEqual(session.pending_segments(), pending)
        for segment, generation in generations.items():
            i = next(iter(session._interior(segment)))
            session.store(i, mask, 1., generation)
            self.assertIsNone(session.mask_at(i))
        np.testing.assert_array_equal(session.mask_at(1), mask)
        np.testing.assert_array_equal(session.mask_at(5), mask)

    def test_fifo_and_helpers(self):
        workers = ts.Workers()
        release = threading.Event()
        seen = []
        def work(i, cancel):
            release.wait(2)
            self.assertFalse(cancel())
            seen.append(i)
            return i
        for i in range(5): workers.submit('tool', work, i, queue=True)
        release.set()
        deadline = time.monotonic()+5
        while len(seen) < 5 and time.monotonic() < deadline: time.sleep(.01)
        self.assertTrue(workers.busy('tool'))
        self.assertEqual([r[2] for r in workers.take()], list(range(5)))
        self.assertFalse(workers.busy('tool'))
        workers.close()
        session = ts.TraceSession(.001, 30, 30, 16, 16)
        session.load_keys([(0., np.ones((16, 16), bool)), (2., np.ones((16, 16), bool))])
        self.assertEqual(len(session.saved_keys()), 1)
        self.assertEqual(session.outside_count(), 1)
        self.assertEqual(session.tracked_count(), 1)
        with tempfile.TemporaryDirectory() as folder:
            cache = ts.FrameCache(2, 16, 16, folder)
            cache.mark_ready(0)
            copy = cache.ready_copy(); copy[:] = False
            self.assertEqual(cache.ready_count(), 1)
            cache.close()

    def test_cache_cleanup_with_worker_error_and_exported_view(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = ts.FrameCache(2, 16, 16, folder)
            workers = ts.Workers()
            def broken(out, cancel):
                view = out[0]
                raise ValueError('decode failed')
            workers.submit('decode', broken, cache.data)
            with workers._condition:
                self.assertTrue(workers._condition.wait_for(
                    lambda: bool(workers._results), timeout=5))
                error = workers._results[0][3]  # Keep the error alive through cache close.
            self.assertIsInstance(error, ValueError)
            self.assertTrue(workers.close())
            self.assertEqual(workers.take(), [])
            cache.close()
            self.assertFalse(os.path.exists(cache.path))

            cache = ts.FrameCache(1, 16, 16, folder)
            mm = cache.data._mmap
            view = memoryview(mm)
            try:
                cache.close()  # An exported buffer must not make shutdown raise.
                self.assertIsNone(cache.data)
            finally:
                view.release()
                mm.close()
                cache.close()
            self.assertFalse(os.path.exists(cache.path))
            with mock.patch.object(ts.np, 'memmap', side_effect=OSError('mapping failed')):
                with self.assertRaises(OSError):
                    ts.FrameCache(1, 16, 16, folder)
            self.assertEqual(list(pathlib.Path(folder).iterdir()), [])

    def test_key_index_validation_and_absent_removal(self):
        session = ts.TraceSession(0, 1, 11, 16, 16)
        mask = np.ones((16, 16), bool)
        session.set_key(0, mask)
        session.set_key(10, mask)
        generation = session._generations[(0, 10)]
        session.store(5, mask, .9, generation)
        version = session.version
        generations = session._generations.copy()
        confidence = session.confidence.copy()
        tracked = session.masks.copy()
        self.assertEqual(session.remove_key(5), [])
        for i in (-1, session.count):
            with self.assertRaises(ValueError): session.set_key(i, mask)
            with self.assertRaises(ValueError): session.remove_key(i)
        self.assertEqual(session.version, version)
        self.assertEqual(session._generations, generations)
        self.assertEqual(session.masks, tracked)
        self.assertEqual(set(session.key_frames()), {0, 10})
        np.testing.assert_array_equal(session.confidence, confidence)

    def test_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = ts.FrameCache(2, 16, 16, folder)
            self.assertIsNone(cache.frame(0))
            cache.data[0] = 80
            cache.mark_ready(0)
            self.assertEqual(cache.frame(0)[0, 0, 0], 80)
            self.assertEqual(cache.gray(0)[0, 0], 80)
            path = cache.path
            cache.close()
            cache.close()
            self.assertFalse(os.path.exists(path))
            stale = pathlib.Path(folder) / 'phosphor-trace-old.frames'
            stale.touch()
            os.utime(stale, (1, 1))
            ts.clean_stale(folder)
            self.assertFalse(stale.exists())
            with mock.patch.object(ts.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(ValueError, 'Not enough free disk space'):
                    ts.FrameCache(2, 16, 16, folder)

    def test_master_keys(self):
        session = ts.TraceSession(0, 10, 21, 16, 16)
        mask = np.ones((20, 30), bool)
        session.load_keys([(0.1, mask), (.2, ~mask), (2., mask)])
        low = session.rebased(0, 1, 3, 32, 24)
        self.assertEqual(len(low.keys), 3)
        self.assertTrue(low.key_frames()[0].all())
        self.assertEqual(low.key_frames()[0].shape, (24, 32))
        self.assertEqual(low.keys[.1].shape, (20, 30))
        narrow = low.rebased(1, 1, 2, 16, 16)
        self.assertEqual(narrow.outside_count(), 2)
        self.assertEqual([t for t, m in narrow.saved_keys()], [2.])
        low.set_key(0, mask)
        self.assertEqual(len(low.keys), 2)
        low.remove_key(0)
        self.assertEqual(len(low.keys), 1)

    def test_tracking_invalidation(self):
        frames, masks = sequence(13)
        session = ts.TraceSession(0, 1, 13, 96, 64)
        with self.assertRaisesRegex(ValueError, 'Paint a mask'):
            session.all_masks()
        for i in (0, 4, 8, 12):
            session.set_key(i, masks[i])
        with self.assertRaisesRegex(ValueError, 'Some frames'):
            session.all_masks()
        with tempfile.TemporaryDirectory() as folder:
            cache = ts.FrameCache(13, 96, 64, folder)
            for i, frame in enumerate(frames):
                cache.data[i] = frame[..., None]
                cache.mark_ready(i)
            session.track(cache)
            self.assertEqual(len(session.all_masks()), 13)
            unchanged = session.masks[10]
            old_generation = session._generations[(0, 4)]
            self.assertEqual(session.set_key(4, masks[4]), [(0, 4), (4, 8)])
            session.store(1, masks[1], 1, old_generation)
            self.assertIsNone(session.mask_at(1))
            session.flows = tt.FlowCache()
            with mock.patch.object(tt, 'flow', wraps=tt.flow) as calculate:
                session.track(cache)
                self.assertEqual(calculate.call_count, 16)
            self.assertEqual(session.masks[10], unchanged)
            self.assertEqual(session.state(4), 'key')
            self.assertEqual(session.state(1), 'tracked')
            cache.close()

    def test_workers(self):
        workers = ts.Workers()
        started, release = threading.Event(), threading.Event()
        cancelled = threading.Event()
        def blocking(cancel):
            started.set()
            release.wait(2)
            if cancel():
                cancelled.set()
            return 1
        workers.submit('track', blocking)
        self.assertTrue(started.wait(2))
        skipped = workers.submit('track', lambda cancel: 2)
        last = workers.submit('track', lambda cancel: 3)
        release.set()
        def broken(cancel):
            raise ValueError('broken')
        workers.submit('preview', broken)
        deadline = time.monotonic() + 5
        while (workers._pending or workers._running) and time.monotonic() < deadline:
            time.sleep(.01)
        results = workers.take()
        self.assertTrue(workers.close())
        self.assertTrue(cancelled.is_set())
        self.assertNotIn(skipped, [r[1] for r in results])
        self.assertIn(('track', last, 3, None), results)
        self.assertTrue(any(isinstance(r[3], ValueError) for r in results))
        self.assertEqual(workers.latest('track'), last)
