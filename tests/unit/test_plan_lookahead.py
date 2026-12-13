"""Lookahead clocks, bounded work and playback lifecycle."""
import math
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch, Mock

import numpy as np

from phosphor.engine import signal_engine as se, occlusion as oc, noise_loops
from phosphor.engine import plan_lookahead as la
from phosphor.engine.composition import Clip, Project, Note, render_song, song_seconds
from tests.unit.test_hidden_lines_planner import cube, step

RATE = 48000


def settings(**kwargs):
    return se.Settings(sample_rate=RATE, shapes=(replace(cube(), transforms=(step('Spin', z=.5),)),), **kwargs)


class LookaheadTests(unittest.TestCase):
    def setUp(self):
        se.scene_plan.cache_clear(); oc.cache_clear(); oc.begin_playback()
        noise_loops.set_realtime(False)

    def tearDown(self):
        noise_loops.set_realtime(False); se.plan_memo_clear()

    def horizon(self, machine=None, project=None, start=0., count_in=0., end=480, worker=None):
        machine = machine or settings()
        composer = None if project is None else (project, start)
        note = la.Note((machine, 'drawing'), composer, RATE, count_in, end)
        (worker or la.Lookahead()).fill(note)
        misses, hidden = se.scene_plan.cache_info().misses, oc.playback_misses()
        times = (end + np.arange(math.ceil(la.HORIZON * RATE))) / RATE
        def render():
            if composer is None: return se.render(times, machine)[0]
            elapsed = times - round(count_in * RATE) / RATE
            return render_song(song_seconds(project, start, np.maximum(0., elapsed)), project, machine)
        noise_loops.set_realtime(True)
        try: realtime = render()
        finally: noise_loops.set_realtime(False)
        self.assertEqual(se.scene_plan.cache_info().misses, misses)
        self.assertEqual(oc.playback_misses(), hidden)
        np.testing.assert_array_equal(realtime, render())
        return note

    def song(self, **kwargs):
        return Project(notes=(Note(0., 8., 60),), clips=(Clip(0., 8., settings(), 'drawing'),), **kwargs)

    def test_horizon_has_no_plan_cache_miss_sandbox(self): self.horizon()
    def test_horizon_has_no_plan_cache_miss_composer(self): self.horizon(project=self.song())
    def test_horizon_has_no_plan_cache_miss_loop_wrap(self):
        self.horizon(project=self.song(loop=True, loop_start=0., loop_end=2.), start=.95)

    def test_horizon_has_no_plan_cache_miss_clip_boundary(self):
        project = replace(self.song(), clips=(Clip(0., 2., settings(), 'drawing'),
                                             Clip(2., 4., settings(), 'drawing')))
        self.horizon(project=project, start=.95)

    def test_horizon_has_no_plan_cache_miss_count_in(self): self.horizon(project=self.song(), count_in=.05)

    def test_horizon_has_no_plan_cache_miss_drawing_hz(self):
        project = replace(self.song(), clips=(Clip(0., 8., settings(drawing_hz=30), 'drawing'),))
        self.horizon(project=project)

    def test_horizon_has_no_plan_cache_miss_switch_sweep(self):
        # An On/Off lane that switches the object off at 1 s (beat 2 at 120 BPM), baked by its clip as in
        # test_switch_sweep; the horizon from 0.95 s crosses the 5 ms sweep window.
        shape = replace(settings().shapes[0], lanes=(('on', ((0., 1., 'hold'), (2., 0., 'hold'), (4., 1., 'hold'))),))
        project = replace(self.song(), clips=(Clip(0., 8., se.Settings(shapes=(shape,)), 'drawing'),))
        machine = settings(switch_sweep_ms=5.)
        note = self.horizon(machine, project=project, start=.95)
        swept = [request for request in la.requests(note, note.end, note.end + math.ceil(la.HORIZON * RATE))
                 if request[2] is not None]
        self.assertTrue(swept)  # Sweep key plans were built ahead, not just the frames' own plans.

    def test_horizon_has_no_plan_cache_miss_after_edit(self):
        worker = la.Lookahead(); self.horizon(worker=worker)
        self.horizon(replace(settings(), drawing_hz=30), end=960, worker=worker)

    def test_scene_without_hide_runs_nothing(self):
        from phosphor.audio.audio_preview import AudioPreview
        player = AudioPreview(); machine = replace(settings(), shapes=(se.Shape(),))
        device = Mock(); device.OutputStream.return_value.latency = .1
        with patch('phosphor.audio.audio_preview.device_rate', return_value=RATE), patch.object(player, '_sounddevice', return_value=device), patch.object(player, '_stream_profiles', return_value=[dict(blocksize=480)]), patch.object(player, '_resolve_device', return_value=(None, '', False)), patch('phosphor.audio.audio_preview.output_devices.refresh'), patch('phosphor.audio.audio_preview.output_devices.device_name', return_value='test'), patch.object(player, '_run'):
            player.start(machine, 'drawing'); player.thread.join()
        player.frames = 480
        block = player._next_block(480)
        expected = se.select_signal(*se.render((480 + np.arange(480))/RATE, machine), machine, 'drawing', clip_output=False).astype('float32')
        np.testing.assert_array_equal(block, np.clip(expected, -1, 1))
        self.assertIsNone(player.lookahead._slot)
        self.assertIsNone(player.lookahead._thread)
        player.stop()

    def test_worker_stops_with_playback(self):
        from phosphor.audio.audio_preview import AudioPreview
        player = AudioPreview()
        worker = player.lookahead
        worker.start(); thread = worker._thread
        player.stop(); thread.join(5)
        self.assertFalse(thread.is_alive()); self.assertFalse(worker.running)

    def test_stale_note_is_dropped(self):
        worker = la.Lookahead()
        old = la.Note((settings(), 'drawing'), None, RATE, 0., 0)
        new = old._replace(parameters=(replace(settings(), drawing_hz=30), 'drawing'), end=9600)
        seen = []
        def build(*request):
            seen.append(request)
            if len(seen) == 1: worker.note(new)
        with patch.object(la, 'build', side_effect=build):
            worker.fill(old)
            self.assertEqual(len(seen), 1)
            worker.fill(new)
        self.assertTrue(all(r[0] is new.parameters[0] for r in seen[1:]))
        self.assertEqual([r[1] for r in seen[1:]], list(range(6, 10)))

    def test_newer_note_of_the_same_state_keeps_the_progress(self):
        # Live MIDI leaves a note every 2.67 ms, faster than a dense plan is built: a newer note of the same state
        # must continue where the fill stopped, not start again at the stream position.
        worker = la.Lookahead(); parameters = (settings(drawing_hz=240), 'drawing')
        old = la.Note(parameters, None, RATE, 0., 0)
        new = old._replace(end=480)  # Pose frame 2 at 240 Hz.
        seen = []
        def build(*request):
            seen.append(request[1])
            if len(seen) == 6: worker.note(new)  # Arrives while frame 5 is being built.
        with patch.object(la, 'build', side_effect=build):
            worker.fill(old)
            self.assertEqual(seen, [0, 1, 2, 3, 4, 5])
            worker.fill(new)
        self.assertEqual(seen[6], 6)  # Not 2: frames 2-5 are already built.
        self.assertEqual(seen[6:], list(range(6, 6 + len(seen) - 6)))

    def test_paced_worker_skips_what_it_cannot_finish_in_time(self):
        # A plan takes 20 ms here; frames that start within LATE_MARGIN such times of the stream position are left to
        # the audio thread (at 60 Hz and a margin of 2: frames 0, 1 and 2). Unpaced fills (tests, Play's prime) skip nothing.
        worker = la.Lookahead(); clock = [0.]; worker._clock = lambda: clock[0]
        worker._build_seconds = .02
        seen = []
        def build(*request):
            seen.append(request[1]); clock[0] += .02
            return True
        note = la.Note((settings(), 'drawing'), None, RATE, 0., 0)
        with patch.object(la, 'build', side_effect=build):
            worker._fill(note, math.ceil(la.HORIZON * RATE), paced=True)
        self.assertEqual(seen[0], math.ceil(la.LATE_MARGIN * .02 * RATE / 800))
        # Each later frame is checked against the stream position at that moment: frames that fell due while it
        # was building are skipped too, so every plan it builds is ready before it is needed.
        for frame in seen: self.assertGreaterEqual(frame * 800, (seen.index(frame) + 1) * .02 * RATE)
        seen.clear(); worker = la.Lookahead(); worker._build_seconds = .02
        with patch.object(la, 'build', side_effect=build):
            worker._fill(note, math.ceil(la.HORIZON * RATE))
        self.assertEqual(seen, list(range(8)))

    def test_request_that_raises_is_dropped(self):
        with patch.object(se, 'frame_plan', side_effect=RuntimeError('bad')) as plan:
            la.Lookahead().fill(la.Note((settings(), 'drawing'), None, RATE, 0., 0))
        self.assertEqual(plan.call_count, 8)

    def test_redraw_budget_is_retried(self):
        with patch.object(se, 'frame_plan', side_effect=[ValueError('budget'), None]) as plan:
            la.build(replace(settings(), shape_redraw_count=32), 0, None, ('clip', 0, 0.))
        self.assertEqual(plan.call_count, 2)
        self.assertEqual(plan.call_args.args[0].shape_redraw_count, 1)

    def test_worker_never_runs_the_fallback(self):
        worker = la.Lookahead(); before = oc.fallback_calls()
        worker.note(la.Note((settings(), 'drawing'), None, RATE, 0., 0))
        with patch.object(oc, 'ensure_compiled', return_value=False), patch.object(oc, 'status', return_value={'ready': False}), patch.object(la, 'build') as build:
            worker.start(); worker._thread.join(5)
        self.assertFalse(worker._thread.is_alive()); build.assert_not_called()
        self.assertEqual(oc.fallback_calls(), before)

    def test_covered_samples_are_not_built_twice(self):
        worker = la.Lookahead(); note = la.Note((settings(), 'drawing'), None, RATE, 0., 0)
        with patch.object(la, 'build') as build:
            worker.fill(note); count = build.call_count
            worker.fill(note)
            self.assertEqual(build.call_count, count)

    def test_running_edit_leaves_note_immediately(self):
        from phosphor.audio.audio_preview import AudioPreview
        player = AudioPreview(); player.thread = Mock(); player.thread.is_alive.return_value = True
        player.frames = 960
        with patch.object(player.lookahead, 'start') as start:
            player.parameters = (settings(), 'drawing')
            start.assert_called_once()
            self.assertIs(player.lookahead._slot.parameters, player.parameters)
            self.assertEqual(player.lookahead._slot.end, 960)
            project = self.song()
            player.composer = (project, .5)
            self.assertIs(player.lookahead._slot.composer, player.composer)

    def test_prime_builds_the_first_horizon(self):
        machine = settings(drawing_hz=240)
        with patch.object(la, 'build') as build:
            la.Lookahead().prime((machine, 'drawing'), None, 0., RATE)
        # 133 ms at 240 Hz: pose frames 0 to 31, built before the stream starts.
        self.assertEqual([call.args[1] for call in build.call_args_list], list(range(32)))

    def test_worker_builds_off_realtime(self):
        worker = la.Lookahead(); completed = threading.Event(); seen = []
        note = la.Note((settings(), 'drawing'), None, RATE, 0., 0)
        def fill(value):
            seen.append((value, noise_loops.realtime(), threading.current_thread().name))
            completed.set()
        with patch.object(oc, 'ensure_compiled', return_value=True), patch.object(oc, 'status', return_value={'ready': True}), patch.object(worker, 'fill', side_effect=fill):
            worker.note(note); worker.start()
            self.assertTrue(completed.wait(5))
            worker.stop(); worker._thread.join(5)
        self.assertEqual(seen, [(note, False, 'hidden-line-lookahead')])

    def test_old_worker_cannot_touch_the_new_run(self):
        worker = la.Lookahead(); entered = threading.Event(); release = threading.Event()
        entered_b = threading.Event(); release_b = threading.Event()
        parameters = (settings(), 'drawing')
        def build(*request):
            if threading.current_thread() is old:
                entered.set(); self.assertTrue(release.wait(5))
            elif threading.current_thread().name == 'hidden-line-lookahead':
                entered_b.set(); self.assertTrue(release_b.wait(5))
        with patch.object(oc, 'ensure_compiled'), patch.object(oc, 'status', return_value={'ready': True}), patch.object(la, 'build', side_effect=build):
            worker.note(la.Note(parameters, None, RATE, 0., 0))
            # Capture the thread before it can enter build.
            with patch.object(threading.Thread, 'start'):
                worker.start(); old = worker._thread
            old.start()
            try:
                self.assertTrue(entered.wait(5)); previous = worker._context
                worker.stop()
                self.assertFalse(worker.wait_stopped(0))
                worker.prime(parameters, None, 0., RATE); worker.start()
                worker.note(la.Note(parameters, None, RATE, 0., 8000))
                self.assertTrue(entered_b.wait(5))
                run = worker._context; state, covered = run.state, run.covered
                # B is computing, so only an old worker could consume this wake.
                run.wake.set(); release.set(); old.join(5)
                self.assertFalse(old.is_alive())
                self.assertTrue(run.wake.is_set())
                self.assertIs(run.state, state); self.assertEqual(run.covered, covered)
                self.assertEqual(previous.covered, 0)
                self.assertTrue(worker.wait_stopped(5))
            finally:
                release.set(); release_b.set(); worker.stop(); worker.wait_stopped(5)

    def test_prime_state_carries_into_the_first_note(self):
        worker = la.Lookahead(); parameters = (settings(), 'drawing')
        with patch.object(la, 'build') as build:
            worker.prime(parameters, None, 0., RATE)
            self.assertEqual([c.args[1] for c in build.call_args_list], list(range(8)))
            build.reset_mock()
            worker.fill(la.Note(parameters, None, RATE, 0., 800))
        self.assertEqual([c.args[1] for c in build.call_args_list], [8])

    def test_every_play_resets_misses(self):
        from phosphor.audio.audio_preview import AudioPreview
        player = AudioPreview(); machine = se.Settings(shapes=(se.Shape(),))
        with oc.feeding(): se.frame_plan(settings(), 0)
        self.assertTrue(oc._latest)
        oc.count_playback_miss(); se._plan_memo['old'] = object()
        device = Mock(); device.OutputStream.return_value.latency = .1
        with patch('phosphor.audio.audio_preview.device_rate', return_value=RATE), patch.object(player, '_sounddevice', return_value=device), patch.object(player, '_stream_profiles', return_value=[dict(blocksize=480)]), patch.object(player, '_resolve_device', return_value=(None, '', False)), patch('phosphor.audio.audio_preview.output_devices.refresh'), patch('phosphor.audio.audio_preview.output_devices.device_name', return_value='test'), patch.object(player, '_run'), patch.object(player.lookahead, 'prime') as prime, patch.object(player.lookahead, 'note') as note:
            player.start(machine, 'drawing'); player.thread.join()
        self.assertEqual(oc.playback_misses(), 0); self.assertFalse(se._plan_memo)
        self.assertFalse(oc._latest)
        self.assertIsNone(player.lookahead._thread); prime.assert_not_called(); note.assert_not_called()
        player.stop()

    def test_failed_stream_open_stops_the_worker(self):
        from phosphor.audio.audio_preview import AudioPreview
        for failure in ('open', 'start'):
            with self.subTest(failure=failure):
                player = AudioPreview(); device = Mock()
                if failure == 'open': device.OutputStream.side_effect = RuntimeError('open failed')
                else:
                    device.OutputStream.return_value.latency = .1
                    device.OutputStream.return_value.start.side_effect = RuntimeError('open failed')
                with patch('phosphor.audio.audio_preview.device_rate', return_value=RATE), patch.object(player, '_sounddevice', return_value=device), patch.object(player, '_stream_profiles', return_value=[dict(blocksize=480), dict(blocksize=960)]), patch.object(player, '_resolve_device', return_value=(None, '', False)), patch('phosphor.audio.audio_preview.output_devices.refresh'), patch.object(player.lookahead, 'stop', wraps=player.lookahead.stop) as stop:
                    with self.assertRaisesRegex(RuntimeError, 'open failed'): player.start(settings(), 'drawing')
                self.assertGreaterEqual(stop.call_count, 3)
                if failure == 'start': self.assertIsNotNone(player.lookahead._thread)
                self.assertFalse(player.lookahead.running); self.assertTrue(player.lookahead.wait_stopped(5))


if __name__ == '__main__': unittest.main()
