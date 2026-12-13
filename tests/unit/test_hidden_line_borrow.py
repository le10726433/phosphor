"""Realtime visibility borrowing never contaminates exact plans."""
import threading
import unittest
from dataclasses import replace
from contextlib import contextmanager

import numpy as np

from phosphor.engine import signal_engine as se, occlusion as oc, noise_loops
from phosphor.engine.plan_lookahead import Lookahead, Note, HORIZON
from tests.unit.test_plan_lookahead import settings, RATE
from tests.unit.test_hidden_lines_planner import cube


@contextmanager
def realtime():
    previous = noise_loops.realtime(); noise_loops.set_realtime(True)
    try: yield
    finally: noise_loops.set_realtime(previous)


class BorrowTests(unittest.TestCase):
    def setUp(self):
        se.scene_plan.cache_clear(); oc.cache_clear(); oc.begin_playback()

    def tearDown(self): se.plan_memo_clear()

    def test_borrowed_plan_is_never_stored(self):
        machine = settings()
        with oc.feeding(): se.frame_plan(machine, 0)
        size = se.scene_plan.cache_info().currsize; visibility = oc.cache_info()['entries']
        borrowed, misses = oc.borrows(), oc.playback_misses()
        with realtime(): se.frame_plan(machine, 1)
        self.assertEqual(oc.borrows(), borrowed + 1)
        self.assertEqual(oc.playback_misses(), misses + 1)
        self.assertEqual(se.scene_plan.cache_info().currsize, size)
        self.assertEqual(oc.cache_info()['entries'], visibility)

    def test_a_third_thread_never_feeds_the_borrow_store(self):
        machine = settings()
        with realtime(): se.frame_plan(machine, 0)
        owner, first = next(iter(oc._latest.items()))
        other = replace(machine, shapes=(cube(),))  # Another rotation, same owner key.
        third = threading.Thread(target=lambda: se.frame_plan(other, 0))
        third.start(); third.join()
        self.assertIs(oc._latest[owner], first)
        before = oc.borrows()
        with realtime(): se.frame_plan(machine, 1)
        self.assertEqual(oc.borrows(), before + 1)
        self.assertIs(oc._latest[owner], first)

    def test_feeding_threads_store(self):
        machine = settings()
        se.frame_plan(machine, 0)
        self.assertFalse(oc._latest)
        se.scene_plan.cache_clear()
        with oc.feeding(): se.frame_plan(machine, 0)
        self.assertTrue(oc._latest)

    def test_memo_is_never_served_to_another_realtime_thread(self):
        machine = settings(); results = []
        started, finish = threading.Event(), threading.Event()
        def first():
            with realtime():
                se.frame_plan(machine, 0)
                results.append(se.frame_plan(machine, 1))
                started.set(); finish.wait(5)
        a = threading.Thread(target=first, daemon=True); a.start()
        self.assertTrue(started.wait(5)); borrowed = results[0]
        self.assertTrue(any(value is borrowed for value in se._plan_memo.values()))
        def second():
            with realtime(): results.append(se.frame_plan(machine, 1))
        b = threading.Thread(target=second, daemon=True); b.start(); b.join(5)
        finish.set(); a.join(5)
        self.assertIsNot(results[1], borrowed)

    def test_one_pose_frame_gets_one_plan(self):
        machine = settings()
        with oc.feeding(): se.frame_plan(machine, 0)
        with realtime():
            borrowed = se.frame_plan(machine, 1)
            self.assertIs(se.frame_plan(machine, 1), borrowed)
            se.plan_memo_end_block()
        exact = se.frame_plan(machine, 1)
        self.assertIsNot(exact, borrowed)
        with realtime():
            self.assertIs(se.frame_plan(machine, 1), borrowed)
            self.assertIs(se.frame_plan(machine, 1), borrowed)
            se.plan_memo_end_block(); se.plan_memo_end_block()
            self.assertIs(se.frame_plan(machine, 1), exact)

    def test_never_borrows_from_another_object(self):
        machine = settings(); shape = replace(machine.shapes[0], uid='')
        machine = replace(machine, shapes=(shape,))
        with oc.feeding(): se.frame_plan(machine, 0)
        before = oc.borrows()
        # Same empty uid at a different index; first object is skipped at this pose.
        changed = replace(machine, shapes=(replace(shape, muted=True), replace(shape, position_x=.2)))
        with realtime(): se.frame_plan(changed, 1)
        self.assertEqual(oc.borrows(), before)
        changed = replace(machine, shapes=(replace(shape, solid='Tetrahedron'),))
        with realtime(): se.frame_plan(changed, 2)
        self.assertEqual(oc.borrows(), before)
        with oc.scoped(('clip', 1, 4.)), realtime(): se.frame_plan(machine, 3)
        self.assertEqual(oc.borrows(), before)

    def test_changed_tested_edges_compute_exactly(self):
        from phosphor.engine.transforms import Param
        machine = settings()
        shape = replace(machine.shapes[0], path_trace=Param(.5, '0.5 + t'))
        machine = replace(machine, shapes=(shape,))
        with oc.feeding(): se.frame_plan(machine, 0)
        before = oc.borrows()
        with realtime(): actual = se.frame_plan(machine, 20)
        self.assertEqual(oc.borrows(), before)
        se.scene_plan.cache_clear()
        expected = se.frame_plan(machine, 20)
        for a, b in zip(actual[:3], expected[:3]): np.testing.assert_array_equal(a, b)

    def test_realtime_without_misses_equals_export(self):
        machine = settings(); note = Note((machine, 'drawing'), None, RATE, 0., 480)
        Lookahead().fill(note)
        times = (480 + np.arange(int(np.ceil(HORIZON * RATE)))) / RATE
        with realtime(): actual = se.render(times, machine)
        expected = se.render(times, machine)
        for a, b in zip(actual, expected): np.testing.assert_array_equal(a, b)
        self.assertEqual(oc.playback_misses(), 0)

    def test_inspection_leaves_stores(self):
        if not oc.ensure_compiled(60): self.skipTest('Numba kernel unavailable')
        machine = settings()
        machine = replace(machine, shapes=tuple(replace(shape, hidden_change='Fade')
                                                for shape in machine.shapes))
        with oc.feeding():
            for frame in range(5): se.frame_plan(machine, frame)
        plans = se.scene_plan.cache_info()
        fade_info, fade_keys = se.fade_store_info(), se.fade_store_keys()
        with oc._cache_lock: latest_keys = tuple(oc._latest)
        self.assertGreater(plans.currsize, 0)
        self.assertTrue(fade_keys)
        self.assertTrue(latest_keys)
        se.inspect_plan(20, machine.drawing_hz, machine.shapes, machine.travel_mode, machine.travel_speed)
        self.assertEqual(se.scene_plan.cache_info(), plans)
        self.assertEqual(se.fade_store_info(), fade_info)
        self.assertEqual(se.fade_store_keys(), fade_keys)
        with oc._cache_lock: self.assertEqual(tuple(oc._latest), latest_keys)

    def test_inspection_is_never_borrowed(self):
        machine = settings()
        with oc.feeding(): se.frame_plan(machine, 0)
        latest = tuple(oc._latest.items())
        self.assertTrue(latest)
        se.inspect_plan(20, machine.drawing_hz, machine.shapes, machine.travel_mode, machine.travel_speed)
        self.assertEqual(tuple(oc._latest), tuple(k for k, v in latest))
        for key, value in latest: self.assertIs(oc._latest[key], value)


if __name__ == '__main__': unittest.main()
