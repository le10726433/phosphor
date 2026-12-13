"""HL1b rule 1: canonical plan keys and sample-independent pose-frame requests."""
import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from phosphor.engine import composition, signal_engine as se, switch_sweep

RATE = 48000
OFF_2_TO_4 = ((0., 1., 'hold'), (2., 0., 'hold'), (4., 1., 'hold'))


def swept_settings():
    a = se.Shape(position_x=-.4, shape_size=.4)
    b = se.Shape(solid='Text', text='A', position_x=.4, shape_size=.4, lanes=(('on', OFF_2_TO_4),))
    clip = composition.Clip(0., 8., se.Settings(shapes=(a, b)), 'drawing')
    project = composition.Project(notes=(composition.Note(0., 8., 58),), clips=(clip,))
    machine = replace(se.Settings(), sample_rate=RATE, switch_sweep_ms=5.)
    return composition.clip_settings(clip, machine, project)


def frame_key(settings, frame, switches=None):
    return se.plan_key(frame, settings.drawing_hz, se.scene_shapes(settings), settings.travel_mode,
                       settings.travel_speed, settings.motion_time_offset, settings.shape_redraw_count,
                       settings.route_mode, settings.tempo, switches, settings.scene_stack)


class FramePlansTests(unittest.TestCase):
    def setUp(self):
        se.scene_plan.cache_clear()

    def tearDown(self):
        se.scene_plan.cache_clear()

    def test_callers_share_one_key(self):
        settings = se.Settings(shapes=(se.Shape(),))
        k0 = 3 * 800 + 10
        se.render(np.arange(k0, k0 + 200) / RATE, settings)
        info = se.scene_plan.cache_info()
        self.assertEqual(info.currsize, 1)
        se.planned_path(3, 60., settings.shapes, settings.travel_mode, settings.travel_speed, 0., 1,
                        scene_stack=settings.scene_stack)
        se.frame_plan(settings, 3)
        kwargs = dict(frame=3, drawing_hz=60., shapes=settings.shapes, mode=settings.travel_mode,
                      speed=settings.travel_speed, motion_time_offset=0., shape_redraw_count=1,
                      route_mode=settings.route_mode, tempo=120., switches=None, scene_stack=settings.scene_stack)
        se.scene_plan(**kwargs)
        self.assertEqual(se.scene_plan.cache_info().hits, info.hits + 3)
        self.assertEqual(se.scene_plan.cache_info().currsize, 1)
        self.assertEqual(se.plan_key(3, 60., settings.shapes, settings.travel_mode, settings.travel_speed),
                         se.plan_key(**kwargs))

    def test_frame_switches_cover_what_a_sweep_frame_asks(self):
        settings = swept_settings()
        real = se.scene_plan
        recorded = []
        def record(*args, **kwargs):
            recorded.append(se.plan_key(*args, **kwargs))
            return real(*args, **kwargs)
        multiple = False
        for frame in range(55, 66):
            with self.subTest(frame=frame):
                switches = se.frame_switches(settings, frame)
                self.assertEqual(len(switches), len(set(switches)))
                multiple |= len(switches) > 1
                if se.frame_sweep(settings, frame) is None:
                    self.assertEqual(switches, (None,))
                expected = {frame_key(settings, frame, value) for value in switches}
                recorded.clear()
                times = np.arange(frame * 800, (frame + 1) * 800) / RATE
                with patch.object(se, 'scene_plan', side_effect=record):
                    se.shape_audio(times, np.linspace(0., 4., len(times)), np.linspace(.2, 1., len(times)), settings)
                self.assertTrue(recorded)
                self.assertTrue(set(recorded) <= expected)
        self.assertTrue(multiple)

    def test_full_frame_sweep_uses_only_segment_keys(self):
        settings = replace(se.Settings(shapes=(se.Shape(),)), switch_sweep_ms=100., switch_fades=((1., False),))
        frame = 56
        swept, events = se.frame_sweep(settings, frame)
        segments = switch_sweep.segments(events, .1, frame / 60., (frame + 1) / 60.)
        expected = []
        for a, b in segments:
            for time in (a, b):
                value = switch_sweep.key_state(swept, events, .1, time)
                if value not in expected: expected.append(value)
        self.assertNotIn(None, expected)
        self.assertEqual(se.frame_switches(settings, frame), tuple(expected))

    def test_samples_unchanged(self):
        settings = swept_settings()
        times = np.arange(int(.75 * RATE), int(1.25 * RATE)) / RATE
        before = se.render(times, settings)
        se.scene_plan.cache_clear()
        for frame in np.unique(np.floor(times * settings.drawing_hz).astype(int)):
            se.planned_path(int(frame), settings.drawing_hz, se.scene_shapes(settings), settings.travel_mode,
                            settings.travel_speed, settings.motion_time_offset, settings.shape_redraw_count,
                            settings.route_mode, settings.tempo, scene_stack=settings.scene_stack)
            for switches in se.frame_switches(settings, frame): se.frame_plan(settings, frame, switches)
        self.assertTrue(np.array_equal(before, se.render(times, settings)))

    def test_frame_switches_at_an_exact_boundary(self):
        settings = se.Settings(shapes=(se.Shape(),), switch_sweep_ms=100., switch_fades=((245 / 60., False),))
        frame = 244; switches = se.frame_switches(settings, frame)
        self.assertIn(None, switches)
        expected = {frame_key(settings, frame, value) for value in switches}
        times = np.arange(frame * 800 - 1, (frame + 1) * 800 + 2) / RATE
        times = times[np.floor(times * settings.drawing_hz) == frame]
        self.assertIn(245 / 60., times)
        real = se.scene_plan; recorded = []
        def record(*args, **kwargs):
            recorded.append(se.plan_key(*args, **kwargs))
            return real(*args, **kwargs)
        with patch.object(se, 'scene_plan', side_effect=record):
            se.shape_audio(times, np.linspace(0., 4., len(times)), np.ones(len(times)), settings)
        self.assertTrue(recorded); self.assertTrue(set(recorded) <= expected)


if __name__ == '__main__':
    unittest.main()
