"""Frequency drive phase, integration, cache and Composer contracts."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
import numpy as np

from phosphor.engine import frequency_drive as f, composition as c, lane_access as lanes, trace_budget as budget
from phosphor.engine import song_edit
from phosphor.engine.automation import gain_at
from phosphor.engine.lane_edit import shift_lane
from phosphor.engine.beam_lanes import SceneColourRow
from phosphor.engine.signal_engine import Settings, Shape, render, validate, source_duration, source_frequency
from phosphor.engine.transforms import Param


class FrequencyTests(TestCase):
    def setUp(self): f.cache_clear()

    def settings(self, param=Param(110., '110+t'), **kw):
        return Settings(drive='frequency', frequency=param, **kw)

    def project(self, param=Param(440., points=((0., .25, 'linear'), (8., 1., 'linear'))), **kw):
        return c.Project(clips=(c.Clip(0., 8., self.settings(param, shapes=(Shape(),))),), chords=True, **kw)

    def test_static_exact(self):
        for value in (.5, 20000.):
            times = np.arange(44100) / 44100.
            source = f.FrequencySource(self.settings(Param(value)))
            music, phase, env = source.at(times)
            self.assertTrue(np.array_equal(phase, value*times))
            self.assertTrue(np.array_equal(music[:, 0], np.sin(2*np.pi*phase)))
            self.assertTrue(np.array_equal(music[:, 1], music[:, 0]))
            self.assertTrue(np.array_equal(env, np.ones(len(times))))
            self.assertTrue(np.array_equal(source.frequency_at(times), np.full(len(times), value)))
        self.assertEqual(f.cache_info().builds, 0)
        self.assertEqual(source_duration(self.settings()), 10.)

    def test_huge_numbers_are_refused_as_values(self):
        # Gemini review of the split: an anchor frame beyond float64's exact range, and ints too large for a float.
        for anchor in ((f.MAX_ANCHOR_FRAME + 1, .25, 110.), (10**20, .25, 110.), (0, 10**400, 110.), (0, .25, 10**400)):
            with self.subTest(anchor=anchor), self.assertRaises(ValueError):
                validate(self.settings(Param(110., points=((0., 1., 'linear'),)), frequency_anchor=anchor))
        validate(self.settings(Param(110., points=((0., 1., 'linear'),)), frequency_anchor=(f.MAX_ANCHOR_FRAME, .25, 110.)))
        with self.assertRaises(ValueError): validate(self.settings(Param(10**400)))

    def test_validation(self):
        for param in (None, Param(0.), Param(20001.), Param(float('nan')), Param(110., 's'),
                      Param(110., 'x'), Param(110., 'y'), Param(110., 'z'), Param(110., 3)):
            with self.subTest(param=param), self.assertRaises(ValueError): validate(self.settings(param))
        with self.assertRaises(ValueError): validate(replace(Settings(), drive='other'))
        validate(self.settings(source='MIDI file'))

    def test_frame_values_and_negative(self):
        param = Param(100., '1/t', ((0., .5, 'linear'), (2., 1., 'linear')), (.5, 0.))
        settings = self.settings(param)
        source = f.FrequencySource(settings)
        t = np.array([-.1, -.001, 0., .001, .01])
        phase = source.at(t)[1]
        self.assertTrue(np.array_equal(phase[:3], 50.*t[:3]))
        self.assertTrue(np.array_equal(source.frequency_at(t)[:3], np.full(3, 50.)))
        self.assertTrue(np.isfinite(phase).all())
        held = f.FrequencySource(self.settings(Param(100., points=param.points)))
        self.assertTrue(np.array_equal(held.at(t)[1], 50.*t))
        clamped = f.frame_frequencies(Param(110., '-1'), 120., 60., 0, 4)
        self.assertTrue(np.array_equal(clamped, np.full(4, .01)))

    def test_blocks_and_shared_timestamps(self):
        for expression in ('55*2**t', '1/t', 'log(t-1)', '1/(t-2)'):
            settings = self.settings(Param(110., expression), shapes=(Shape(),))
            source = f.FrequencySource(settings)
            for rate in (44100, 48000):
                times = np.arange(3*rate) / rate
                full = source.at(times)
                for channel in range(3):
                    blocked = np.concatenate([source.at(times[i:i+rate//100])[channel]
                                              for i in range(0, len(times), rate//100)])
                    self.assertTrue(np.array_equal(full[channel], blocked), (expression, rate, channel))
                # Exercise shaping and the public Sandbox render path too.
                ts = times[:rate]
                full = render(ts, settings)[2]
                blocks = np.concatenate([render(ts[i:i+rate//100], settings)[2] for i in range(0, rate, rate//100)])
                self.assertTrue(np.array_equal(full, blocks))
            a, b = 441*np.arange(300)/44100., 480*np.arange(300)/48000.
            self.assertTrue(np.array_equal(a, b))
            self.assertTrue(np.array_equal(source.at(a)[1], source.at(b)[1]))
            a = source.at(np.arange(3*44100)/44100.)[1][::441]
            b = source.at(np.arange(3*48000)/48000.)[1][::480]
            self.assertTrue(np.array_equal(a, b))

    def test_tempo_and_glide_bounds(self):
        p = Param(110., '100+p')
        self.assertEqual(f.frame_frequencies(p, 120., 60., 60, 1)[0], 102.)
        self.assertEqual(f.frame_frequencies(p, 60., 60., 60, 1)[0], 101.)
        param = Param(20000., points=((0., .25, 'linear'), (8., 1., 'linear')), clock=(.5, 0.))
        for rate in (44100, 48000):
            source = f.FrequencySource(self.settings(param))
            t = np.arange(rate) / rate
            phase = source.at(t)[1]
            k = np.floor(t[:-1]*60).astype(int)
            frequencies = f.frame_frequencies(param, 120., 60., 0, 62)
            crossing = np.floor(t[1:]*60).astype(int) != k
            low = frequencies[k]
            high = frequencies[k + 1 + crossing.astype(int)]
            self.assertTrue(np.all(np.diff(phase) >= low/rate * (1-1e-9)))
            self.assertTrue(np.all(np.diff(phase) <= high/rate * (1+1e-9)))
        project = self.project(Param(110., '100+p'), tempo_changes=((2., 60.),))
        clip = project.clips[0]
        settings = c.clip_settings(clip, Settings(), project)
        times = np.arange(180)/60.
        tempo = c.clip_lane_clock(clip, project)[1]
        np.testing.assert_array_equal(f.FrequencySource(settings).frequency_at(times), 100+tempo.beats(times))

    def test_composer_blocks_chords_and_edits(self):
        project = self.project()
        for rate in (44100, 48000):
            machine = Settings(sample_rate=rate)
            ts = np.arange(rate) / rate
            full = c.render_song(ts, project, machine)
            blocked = np.concatenate([c.render_song(ts[i:i+rate//100], project, machine)
                                      for i in range(0, rate, rate//100)])
            self.assertTrue(np.array_equal(full, blocked))
            self.assertTrue(np.array_equal(full, c.render_song(ts, replace(project, chords=False), machine)))
        before = f.cache_info().builds
        clip = replace(project.clips[0], settings=replace(project.clips[0].settings,
                       colour=(SceneColourRow('intensity', True, (Param(2.),)),)))
        c.render_song(ts, replace(project, clips=(clip,)), replace(machine, corner_dwell_us=1.))
        self.assertEqual(before, f.cache_info().builds)
        self.assertFalse(c.render_song(ts, project, machine, source_only=True).any())
        negative = replace(clip, time_offset=-1.)
        p = replace(project, clips=(negative,))
        local = np.array([-.5, -.4])
        source = f.FrequencySource(c.clip_settings(negative, machine, p))
        expected = render(np.zeros(2), c.clip_settings(negative, machine, p), c._TrueTimeSource(source, local))[2]
        self.assertTrue(np.array_equal(c.render_song(np.array([0., .1]), p, machine), expected))

    def test_cache_chunks_eviction_threads(self):
        settings = self.settings()
        source = f.FrequencySource(settings)
        t = np.array([0., 20., 40.])
        expected = source.at(t)[1]
        f.cache_clear()
        with patch.object(f, 'FREQUENCY_CACHE_BYTES', 1):
            self.assertTrue(np.array_equal(expected, source.at(t)[1]))
            self.assertEqual(f.cache_info().chunks, 0)
        f.cache_clear()
        with ThreadPoolExecutor(2) as pool:
            values = list(pool.map(lambda _: source.at(t)[1], range(2)))
        self.assertTrue(np.array_equal(values[0], values[1]))
        self.assertTrue(np.array_equal(expected, values[0]))
        f.prefill(settings, 60.)
        builds = f.cache_info().builds
        source.at(np.array([60.01]))
        self.assertEqual(builds, f.cache_info().builds)
        with patch.object(f, 'FREQUENCY_CACHE_KEYS', 2):
            for i in range(4): f.FrequencySource(self.settings(Param(110., f'110+{i}*t'))).at(np.array([0.]))
            self.assertLessEqual(f.cache_info().keys, 2)

    def test_cycle(self):
        for value in (110., .01):
            p = self.project(Param(value))
            for seconds in (1., 3.9999):
                span, reason = c.frequency_cycle(p, seconds)
                self.assertEqual(span, c.cycle_span(p, seconds))
                if value == .01:
                    self.assertIsNone(span); self.assertEqual(reason, c.FREQUENCY_TOO_LOW)
                    self.assertEqual(c.song_cycle(p, seconds, Settings())[2], reason)
                else:
                    self.assertAlmostEqual(span[1]-span[0], 1/value)
                    self.assertGreaterEqual(span[0], 0.); self.assertLessEqual(span[1], 4.)
        self.assertEqual(c.song_cycle(p, 5., Settings()), (None, None, c.NO_CYCLE))
        p = replace(self.project(Param(5.)), clips=(c.Clip(0., .01, self.settings(Param(5.))),))
        self.assertEqual(c.frequency_cycle(p, .001), (None, c.NO_WHOLE_CYCLE))

    def test_prefill_future_clip(self):
        for local_time, time_offset in ((False, 0.), (True, 240.)):
            with self.subTest(local_time=local_time, time_offset=time_offset):
                f.cache_clear()
                settings = self.settings(shapes=(Shape(),))
                clip = c.Clip(120., 10., settings, local_time=local_time, time_offset=time_offset)
                project = c.Project(bpm=60., clips=(clip,))
                machine = Settings()
                c.prefill_frequencies(project, machine, 0.)
                builds = f.cache_info().builds
                self.assertGreater(builds, 0)
                c.render_song(120. + np.arange(480) / machine.sample_rate, project, machine)
                self.assertEqual(f.cache_info().builds, builds)

    def test_cycle_at_minimum_inspection_frequency(self):
        project = self.project(Param(5.))
        span, reason = c.frequency_cycle(project, 2.)
        self.assertEqual(reason, '')
        self.assertIsNotNone(span)
        self.assertAlmostEqual(span[1] - span[0], .2)

    def test_baked_frequency_cache_capacity(self):
        self.assertGreaterEqual(c._baked_frequency.cache_info().maxsize, f.FREQUENCY_CACHE_KEYS)

    def test_expression_cycle_and_clock(self):
        class Clock:
            def beats(self, t): return np.where(t < 1., 2*t, 2+(t-1))
        param = Param(110., '100+p')
        values = f.frame_frequencies(param, Clock(), 60., 0, 121)
        self.assertEqual(values[60], 102.)
        self.assertEqual(values[120], 103.)
        project = self.project(Param(110., '100+t'))
        start, end = c.frequency_cycle(project, 1.)[0]
        source = f.FrequencySource(c.clip_settings(project.clips[0], Settings(), project))
        phase = source.at(np.array([start, end]))[1]
        self.assertAlmostEqual(phase[1]-phase[0], 1.)
        self.assertAlmostEqual(phase[0], round(phase[0]))

    def test_long_clip_cycle_work(self):
        settings = self.settings(Param(110., '110+20*sin(t)'))
        project = c.Project(clips=(c.Clip(0., 1200., settings),), chords=True)
        with patch.object(f, 'frame_frequencies', wraps=f.frame_frequencies) as evaluate:
            start, end = c.frequency_cycle(project, 300.)[0]
            last_chunk = int(300.4*settings.drawing_hz)//f.CHUNK_FRAMES
            self.assertTrue(all(call.args[3] <= last_chunk*f.CHUNK_FRAMES for call in evaluate.call_args_list))
        source = f.FrequencySource(c.clip_settings(project.clips[0], Settings(), project))
        phase = source.at(np.array([start, end]))[1]
        self.assertAlmostEqual(phase[1]-phase[0], 1.)
        self.assertGreaterEqual(start, 299.6); self.assertLessEqual(end, 300.4)

    def test_chunk_evaluation_shape_and_readonly(self):
        settings = self.settings()
        source = f.FrequencySource(settings)
        with patch.object(f, 'frame_frequencies', wraps=f.frame_frequencies) as evaluate:
            f.prefill(settings, 40.)
            self.assertEqual(evaluate.call_count, 3)
            for i, call in enumerate(evaluate.call_args_list):
                self.assertEqual(call.args[3:], (i*f.CHUNK_FRAMES, f.CHUNK_FRAMES+1))
        a, b = f._chunk(source.key, 0)
        self.assertFalse(a.flags.writeable); self.assertFalse(b.flags.writeable)
        self.assertLessEqual(f.cache_info().bytes, f.FREQUENCY_CACHE_BYTES)

    def test_lanes_split_and_bars(self):
        project = self.project()
        clip = project.clips[0]; key = ('scene_frequency', 'value')
        self.assertIn(key, lanes.automatable(clip))
        self.assertEqual(lanes.block_of(key), ('scene_frequency',))
        self.assertEqual(lanes.label(clip, key), 'Frequency')
        self.assertEqual(lanes.static_value(clip, key), 440.)
        self.assertIn('Scene › Frequency', [b.title for b in lanes.blocks(clip)])
        for bad in (('scene_frequency',), ('scene_frequency', 'other')):
            with self.assertRaises(ValueError): lanes.block_of(bad)
        split = c.split_clip(project, 0, 4.)
        ts = np.arange(48000)/48000. + 1.5
        self.assertEqual(lanes.get_points(split.clips[1], key), shift_lane(clip.settings.frequency.points, -4.))
        original = c.clip_settings(clip, Settings(), project).frequency
        right = c.clip_settings(split.clips[1], Settings(), split).frequency
        times = np.arange(200, 400)/100.
        np.testing.assert_array_equal(gain_at(original.points, original.clock, times), gain_at(right.points, right.clock, times))
        # Insert before a clip: points stay clip-relative, and its local render is unchanged.
        moved = replace(clip, start=4.)
        before = replace(project, clips=(moved,))
        inserted = song_edit.insert_bars(before, 1, 1)
        self.assertEqual(inserted.clips[0].start, moved.start + 4.)
        self.assertEqual(inserted.clips[0].settings.frequency.points, moved.settings.frequency.points)
        ts = 1.5 + np.arange(1024)/1024.  # Exact same local floats after either song offset.
        np.testing.assert_array_equal(c.render_song(ts+2., before, Settings()), c.render_song(ts+4., inserted, Settings()))
        restored = song_edit.delete_bars(inserted, 1, 1)
        np.testing.assert_array_equal(c.render_song(ts+2., before, Settings()), c.render_song(ts+2., restored, Settings()))
        moved = replace(clip, start=4.)
        a = f.FrequencySource(c.clip_settings(clip, Settings(), project))
        b = f.FrequencySource(c.clip_settings(moved, Settings(), replace(project, clips=(moved,))))
        self.assertTrue(np.array_equal(a.at(ts)[1], b.at(ts)[1]))

    def test_split_phase_continuity(self):
        project = self.project(Param(110., '110+20*sin(t)'))
        split = c.split_clip(project, 0, 4.)
        ts = np.arange(48000)/48000. + 1.5
        self.assertTrue(np.array_equal(c.render_song(ts, project, Settings()), c.render_song(ts, split, Settings())))

    def test_trace_budget(self):
        for param, expected in ((Param(440.), 440.), (Param(440., points=((0., .25, 'hold'),)), 440.),
                                (Param(440., '100+t'), 110.), (Param(440., 'sqrt(-1)'), 440.)):
            settings = self.settings(param)
            self.assertEqual(budget.sandbox_range(settings).top_hz, expected)
            self.assertEqual(budget.sandbox_range(settings).assumed, False)
        self.assertEqual(budget.composer_range(self.project(Param(440., '100+t')), 0).top_hz, 104.)
        project = self.project(Param(440., '100+t'))
        project = replace(project, clips=(replace(project.clips[0], time_offset=2.),))
        self.assertEqual(budget.composer_range(project, 0).top_hz, 105.)

    def assert_split_render(self, project, beat, split=None, exact=False):
        split = c.split_clip(project, 0, beat) if split is None else split
        cut = float(project.seconds(beat))
        times = cut - .3 + np.arange(48000) / 48000.
        expected = c.render_song(times, project, Settings())
        for block in (480, 48000):
            actual = np.concatenate([c.render_song(times[i:i+block], split, Settings())
                                     for i in range(0, len(times), block)])
            if exact: np.testing.assert_array_equal(actual, expected)
            else: np.testing.assert_allclose(actual, expected, atol=1e-9, rtol=0)
        return split

    def test_split_lane_render_variants(self):
        for expression, changes, local in (('', (), True), ('', ((2., 80.),), True),
                                            ('', (), False), ('200+10*t+2*p', (), True)):
            with self.subTest(expression=expression, changes=changes, local=local):
                project = self.project(Param(440., expression, ((0., .25, 'linear'), (8., 1., 'linear'))),
                                       tempo_changes=changes)
                project = replace(project, clips=(replace(project.clips[0], start=2., local_time=local),))
                split = self.assert_split_render(project, 5.137)
                self.assertIsNone(split.clips[0].settings.frequency_anchor)
                self.assertIsNotNone(split.clips[1].settings.frequency_anchor)

    def test_split_twice_and_drag_before_anchor(self):
        project = self.project()
        split = c.split_clip(project, 0, 3.137)
        twice = c.split_clip(split, 1, 5.231)
        self.assert_split_render(project, 5.231, twice)
        right = split.clips[1]
        anchor = right.settings.frequency_anchor
        dragged = replace(right, start=2., length=right.end-2., time_offset=2.)
        extended = replace(project, clips=(dragged,))
        before = c.split_clip(extended, 0, 2.4)
        self.assertNotEqual(before.clips[1].settings.frequency_anchor, anchor)
        self.assert_split_render(extended, 2.4, before)
        settings = c.clip_settings(dragged, Settings(), extended)
        self.assertIsNone(settings.frequency_anchor)
        source = f.FrequencySource(settings)
        ts = np.linspace(float(extended.seconds(dragged.start)), float(extended.seconds(dragged.end)), 101, endpoint=False)
        np.testing.assert_allclose(source.frequency_at(ts),
                                   settings.frequency.value * gain_at(settings.frequency.points, settings.frequency.clock, ts),
                                   atol=1e-12, rtol=0)

    def test_split_tempo_change_and_undo(self):
        project = self.project(bpm=120.)
        split = c.split_clip(project, 0, 4.)
        right = split.clips[1]
        self.assertEqual(right.settings.frequency_anchor, (120, 0., 275.))
        machine = Settings()
        original_times = 2. + np.arange(4800)/48000.
        original = c.render_song(original_times, split, machine)
        for bpm in (240., 60.):
            with self.subTest(bpm=bpm):
                changed = replace(split, bpm=bpm)
                unsplit = replace(project, bpm=bpm)
                settings = c.clip_settings(right, machine, changed)
                self.assertEqual(settings.frequency_anchor, None if bpm == 240. else right.settings.frequency_anchor)
                ts = np.linspace(float(changed.seconds(4.)), float(changed.seconds(8.)), 101, endpoint=False)
                expected = f.FrequencySource(c.clip_settings(project.clips[0], machine, unsplit))
                actual = f.FrequencySource(settings).frequency_at(ts)
                np.testing.assert_allclose(actual, expected.frequency_at(ts), atol=1e-12, rtol=0)
                self.assertGreater(actual[-1], actual[0])
                c.render_song(ts, changed, machine)
                if bpm == 240.:
                    clean_right = replace(right, settings=replace(right.settings, frequency_anchor=None))
                    clean = replace(changed, clips=(changed.clips[0], clean_right))
                    np.testing.assert_array_equal(c.render_song(ts, changed, machine), c.render_song(ts, clean, machine))
        np.testing.assert_array_equal(c.render_song(original_times, split, machine), original)

    def test_sandbox_ignores_anchor(self):
        param = Param(440., points=((0., .25, 'linear'), (8., 1., 'linear')), clock=(.5, 0.))
        settings = self.settings(param, shapes=(Shape(),))
        anchored = replace(settings, frequency_anchor=(120, .37, 275.))
        ts = np.arange(144000)/48000.
        for actual, expected in zip(render(ts, anchored), render(ts, settings)):
            np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(source_frequency(ts, anchored), source_frequency(ts, settings))

    def test_sandbox_prefill_matches_render_key(self):
        # Gemini review of the "in effect" fix: the Sandbox prefills the key its render uses (anchor stripped).
        from phosphor.engine.signal_engine import without_anchor
        settings = self.settings(Param(440., '200+10*t'), frequency_anchor=(120, .37, 275.), shapes=(Shape(),))
        f.prefill(without_anchor(settings), 1.)
        builds = f.cache_info().builds
        render(np.arange(480)/48000., settings)
        self.assertEqual(f.cache_info().builds, builds)
        plain = Settings()
        self.assertIs(without_anchor(plain), plain)

    def test_split_keeps_in_effect_anchor_near_zero_and_never_stores_inactive(self):
        # A clip starting a hair before scene time 0 (inside the 1e-6 tolerance) keeps its frame-0 anchor when cut there.
        param = Param(440., points=((0., .25, 'linear'), (8., 1., 'linear')))
        clip = c.Clip(0., 8., self.settings(param, frequency_anchor=(0, .5, 220.), shapes=(Shape(),)), time_offset=-1e-9)
        project = c.Project(clips=(clip,), chords=True)
        self.assertEqual(c.effective_anchor(clip, project), (0, .5, 220.))
        split = c.split_clip(project, 0, 5e-10)
        right = split.clips[1]
        self.assertIsNotNone(right.settings.frequency_anchor)
        self.assertEqual(right.settings.frequency_anchor[0], 0)
        # Every anchor Split stores is in effect on the right clip.
        for beat in (5e-10, 1.3, 4.):
            right = c.split_clip(project, 0, beat).clips[1]
            anchor = right.settings.frequency_anchor
            self.assertTrue(anchor is None or c.effective_anchor(right, project) == anchor)

    def test_effective_anchor_boundary(self):
        anchor = (120, .25, 275.)
        for changes in ((), ((1., 90.),)):
            project = self.project(bpm=120., tempo_changes=changes)
            for local in (True, False):
                for delta, active in ((0., True), (-1e-7, True), (-1e-5, False)):
                    start = float(project.beats((120 + delta)/60.))
                    clip = replace(project.clips[0], start=start, time_offset=start, local_time=local,
                                   settings=replace(project.clips[0].settings, frequency_anchor=anchor))
                    self.assertEqual(c.effective_anchor(clip, project), anchor if active else None)
                    self.assertEqual(c.clip_settings(clip, Settings(), project).frequency_anchor, anchor if active else None)

    def test_split_warms_playback_chunks(self):
        for changes in ((), ((2., 80.),)):
            project = self.project(tempo_changes=changes)
            with patch.object(f, 'frame_frequencies', wraps=f.frame_frequencies) as evaluate:
                split = c.split_clip(project, 0, 4.)
                builds = evaluate.call_count
                self.assertGreater(builds, 0)
                ts = float(project.seconds(4.)) + np.arange(480)/48000.
                c.render_song(ts, split, Settings())
                self.assertEqual(evaluate.call_count, builds)

    def test_split_before_zero_clears_inactive_anchor(self):
        project = self.project()
        clip = replace(project.clips[0], time_offset=-4.,
                       settings=replace(project.clips[0].settings, frequency_anchor=(120, .25, 275.)))
        project = replace(project, clips=(clip,))
        split = self.assert_split_render(project, 1.137)
        self.assertIsNone(split.clips[1].settings.frequency_anchor)

    def test_split_rounding_keeps_effective_source_start(self):
        project = self.project()
        start = (120 - 1e-7)/30.
        clip = replace(project.clips[0], start=start, time_offset=start,
                       settings=replace(project.clips[0].settings, frequency_anchor=(120, .25, 275.)))
        project = replace(project, clips=(clip,))
        self.assertIsNotNone(c.effective_anchor(clip, project))
        split = c.split_clip(project, 0, start + 1e-10)
        self.assertEqual(split.clips[1].settings.frequency_anchor, (120, .25, 275.))

    def test_split_static_and_expression_exact(self):
        for param in (Param(110.), Param(110., '110+20*sin(t)')):
            project = self.project(param)
            split = self.assert_split_render(project, 3.137, exact=True)
            self.assertIsNone(split.clips[1].settings.frequency_anchor)

    def test_split_lane_edges(self):
        linear = ((0., .25, 'linear'), (4., 1., 'linear'))
        hold = ((0., .25, 'hold'), (4., 1., 'linear'))
        curve = ((0., .25, 'curve', .1, .9), (8., 1., 'linear'))
        for points, beat, offset in ((linear, 3., 0.), (linear, 4., 0.), (linear, 5.137, 0.),
                                      (hold, 3.137, 0.), (curve, 3.137, 0.),
                                      (linear, 1.137, -4.), (linear, 5.137, -4.)):
            with self.subTest(points=points, beat=beat, offset=offset):
                project = self.project(Param(440., points=points))
                project = replace(project, clips=(replace(project.clips[0], time_offset=offset),))
                split = self.assert_split_render(project, beat)
                if beat+offset < 0: self.assertIsNone(split.clips[1].settings.frequency_anchor)
        flat = self.project(Param(.01, points=((0., 1., 'linear'), (8., 1., 'linear'))))
        split = self.assert_split_render(flat, 3.137)
        self.assertTrue(0 <= split.clips[1].settings.frequency_anchor[1] < 1)
        self.assertEqual(-1e-20 % 1., 1.)
        self.assertEqual(f.anchor_phase(-1e-20), 0.)

    def test_split_near_max_beats(self):
        project = self.project(Param(20000., points=((0., .5, 'linear'), (16., 1., 'linear'))))
        clip = replace(project.clips[0], start=90000., length=16.)
        project = replace(project, clips=(clip,))
        split = c.split_clip(project, 0, 90008.3)
        right = split.clips[1]
        ts = float(project.seconds(90008.3)) + np.arange(1000)/48000.
        a = f.FrequencySource(c.clip_settings(clip, Settings(), project))
        b = f.FrequencySource(c.clip_settings(right, Settings(), split))
        pa = a.at(ts-float(project.seconds(clip.start-clip.time_offset)))[1]
        pb = b.at(ts-float(project.seconds(right.start-right.time_offset)))[1]
        error = pa-pb
        np.testing.assert_allclose(error, np.round(error), atol=1e-6, rtol=0)

    def test_anchor_chunks_prefill_and_cycle(self):
        split = c.split_clip(self.project(), 0, 5.137)
        right = split.clips[1]; k, phase, value = right.settings.frequency_anchor
        project = replace(split, clips=(right,))
        settings = c.clip_settings(right, Settings(), project)
        f.cache_clear()
        with patch.object(f, 'frame_frequencies', wraps=f.frame_frequencies) as evaluate:
            c.prefill_frequencies(project, Settings(), float(project.seconds(right.start)) + 1.)
            builds = evaluate.call_count
            c.render_song(float(project.seconds(right.start)) + np.arange(480)/48000., project, Settings())
            self.assertEqual(evaluate.call_count, builds)
            self.assertGreater(builds, 0)
            for call in evaluate.call_args_list:
                self.assertGreaterEqual(call.args[3], k)
                self.assertEqual((call.args[3]-k) % f.CHUNK_FRAMES, 0)
                self.assertEqual(call.args[4], f.CHUNK_FRAMES+1)
        source = f.FrequencySource(settings)
        self.assertEqual(source.frame_state(k), (phase, value))
        with self.assertRaises(ValueError): source.frame_state(k-1)
        start, end = c.frequency_cycle(project, float(project.seconds(right.start))+.01)[0]
        phases = source.at(np.array([start, end]))[1]
        self.assertAlmostEqual(phases[1]-phases[0], 1.)

    def test_notes_lane_split_then_frequency(self):
        project = self.project()
        notes = replace(project, clips=(replace(project.clips[0], settings=replace(project.clips[0].settings, drive='notes')),))
        split = c.split_clip(notes, 0, 3.137)
        split = replace(split, clips=tuple(replace(clip, settings=replace(clip.settings, drive='frequency')) for clip in split.clips))
        self.assert_split_render(project, 3.137, split)

    def test_anchor_boundary_rounding_and_chunks(self):
        settings = self.settings(frequency_anchor=(123, .25, 87.))
        source = f.FrequencySource(settings)
        ts = np.array([123/60., (123+1024)/60., (123+2048)/60.])
        with patch.object(f, 'frame_frequencies', wraps=f.frame_frequencies) as evaluate:
            phase = source.at(ts)[1]
            self.assertEqual(phase[0], .25)
            self.assertEqual([call.args[3] for call in evaluate.call_args_list], [123, 1147, 2171])
        for j in (123, 124, 1147, 2171):
            p, frequency = source.frame_state(j)
            self.assertAlmostEqual(source.at(np.array([j/60.]))[1][0], p)
            self.assertAlmostEqual(source.frequency_at(np.array([j/60.]))[0], frequency)
        with patch.object(f, 'FREQUENCY_CACHE_BYTES', 1):
            f.cache_clear()
            np.testing.assert_array_equal(source.at(ts)[1], phase)
        other = f.FrequencySource(replace(settings, frequency_anchor=(123, .75, 97.)))
        self.assertNotEqual(other.key, source.key)
        self.assertEqual(other.frame_state(123), (.75, 97.))

    def test_anchor_cycle_inspector_context(self):
        from types import SimpleNamespace
        try:
            from phosphor.editor import cycle_inspector as inspector
        except ModuleNotFoundError as error:
            self.skipTest(str(error))
        split = c.split_clip(self.project(), 0, 3.137)
        right = split.clips[1]
        pose = right.settings.frequency_anchor[0]/right.settings.drawing_hz - .01
        window = SimpleNamespace(output_settings=lambda: Settings(), output_project=lambda: split)
        panel = SimpleNamespace(window=window, frozen=(inspector.COMPOSER, 1, pose, 0.))
        settings, actual_pose, pitch = inspector.CycleInspectorPanel.context(panel)
        self.assertEqual(settings.frequency_anchor, right.settings.frequency_anchor)
        self.assertEqual(actual_pose, pose)
        self.assertEqual(pitch, right.settings.frequency_anchor[2])

    def test_unanchored_golden_integral_and_constant_anchor(self):
        settings = self.settings(Param(110., '110+t'), drawing_hz=64.)
        source = f.FrequencySource(settings)
        frames = np.arange(f.CHUNK_FRAMES+1)/settings.drawing_hz
        values = 110+frames
        sums = np.concatenate(([0.], np.cumsum((values[:-1]+values[1:])*(.5/settings.drawing_hz))))
        np.testing.assert_array_equal(source.at(frames[:-1])[1], sums[:-1])
        ts = np.arange(48000)/48000.
        static = self.settings(Param(.01))
        anchored = replace(static, frequency_anchor=(120, .75, 20000.))
        np.testing.assert_array_equal(render(ts, static)[2], render(ts, anchored)[2])
