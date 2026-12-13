import _path
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication
from _handcheck import PlaybackCapture, check, finish, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q, trace_batch_window, video_export
from phosphor.engine import video_trace
from phosphor.engine.composition import Note
from phosphor.engine.trace_budget import smoothing_value
from video_fixture import write_test_video

q.configure_graphics()
app = QApplication([])

with TemporaryDirectory() as folder, \
     patch.object(video_trace, 'store_dir', lambda: Path(folder) / 'bakes'), \
     patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
    w.audio.device = SimulatedDevice(48000, rates=(48000, 96000))
    w.audio.requested_rate = 48000
    w.confirm_project = lambda *args: True
    w.show()

    def close_tracer():
        if getattr(w, 'video_tracer', None) is not None:
            w.video_tracer.dispose()
            app.processEvents()

    def open_add(video, seconds, mode):
        assert video_export.find_ffmpeg(), 'ffmpeg is required for the Video Tracer fixture'
        w.pick_video_file = lambda *args: str(video)
        w.add_object(q.VIDEO_TRACE_OBJECT)
        tracer = w.video_tracer
        tracer.wait_idle()
        tracer.tracer_out.setValue(seconds)
        tracer.tracer_mask.setCurrentText(mode)
        tracer.tracer_strokes.setValue(2)
        tracer.wait_idle()
        return tracer

    def change_rate(rate):
        w.apply_signal_preferences(dict(w.signal_preferences, output_rate=rate))
        assert w.audio.expected_rate() == rate, f'output rate was {w.audio.expected_rate()}, requested {rate}'

    def open_batch():
        for i in range(w.shape_list.count()):
            w.shape_list.item(i).setSelected(True)
        menu = w.build_object_menu(0)
        next(a for a in menu.actions() if a.objectName() == 'rebake_traces_action').trigger()
        batch = w.trace_batch
        batch.batch_smoothing.setCurrentText('Medium')
        batch.batch_detail.setCurrentText('Auto')
        return menu, batch

    def verify_pacing(rate):
        root = Path(__file__).resolve().parents[2]
        result_path = Path(folder) / f'pacing-{rate}.json'
        run = subprocess.run(
            [sys.executable, str(root / 'tools' / 'measure_pacing.py'), '--only', 'tracer_bake',
             '--simulate-rate', str(rate), '--stopped', '0', '--warm', '.25',
             '--playing', '4', '--json', str(result_path)],
            cwd=root, capture_output=True, text=True, timeout=25)
        assert run.returncode == 0 and result_path.is_file(), (
            f'tracer_bake exited {run.returncode}: {run.stdout[-1000:]} {run.stderr[-1000:]}')
        result = json.loads(result_path.read_text())['tracer_bake']
        assert not result.get('error') and result.get('phases'), (
            f'{rate} Hz tracer_bake: {result.get("error")}\n{run.stdout[-1000:]}\n{run.stderr[-1000:]}')
        play = result['phases']['playing']
        assert result['device_sample_rate'] == rate, result['device_sample_rate']
        assert result['tracer_bakes'] > 0, (rate, 'no tracer_bake passes completed')
        assert play['audio_frames'] and not play['audio_error'], play.get('audio_error')
        assert play['audio_underruns'] == 0, f'{rate} Hz tracer_bake: {play["audio_underruns"]} underruns'

    try:
        with check('vt4-04'):
            video = write_test_video(Path(folder) / 'notes.avi', width=160, height=120)
            w.set_project(replace(w.project, notes=(Note(0., 4., 36),)))
            change_rate(48000)
            tracer = open_add(video, 1., 'Brightness')
            try:
                assert tracer.tracer_auto_detail.isChecked()
                low = tracer.tracer_points.value()
                assert abs(low - 1470) <= 3, low
                assert '48 kHz, highest note C2 (65 Hz): 1,468 points' in tracer.budget.text()
                tracer.tracer_bake.click()
                tracer.wait_idle(30)
                assert w.scene.shape.trace.settings.points == low
            finally:
                close_tracer()
            w.set_project(replace(w.project, notes=(Note(0., 2., 36), Note(2., 2., 48))))
            w.trace_edit.click()
            tracer = w.video_tracer
            try:
                tracer.wait_idle()
                tracer.tracer_auto_detail.click()
                assert tracer.tracer_points.value() == 734
                assert '48 kHz, highest note C3 (131 Hz): 734 points' in tracer.budget.text()
            finally:
                close_tracer()
            w.set_project(replace(w.project, notes=(Note(0., 4., 72),)))
            w.trace_edit.click()
            tracer = w.video_tracer
            try:
                tracer.wait_idle()
                assert not tracer.tracer_auto_detail.isChecked()
                assert tracer.tracer_points.value() == low
                tracer.tracer_auto_detail.click()
                high = tracer.tracer_points.value()
                assert abs(high - 180) <= 4, high
                assert '48 kHz, highest note C5 (523 Hz): 183 points' in tracer.budget.text()
                tracer.tracer_bake.click()
                tracer.wait_idle(30)
                assert w.scene.shape.trace.settings.points == high
                change_rate(96000)
                tracer.tracer_auto_detail.click()
                tracer.tracer_auto_detail.click()
                assert abs(tracer.tracer_points.value() - 2 * high) <= 1
                assert '96 kHz, highest note C5 (523 Hz): 367 points' in tracer.budget.text()
            finally:
                close_tracer()

        with check('vt4-05'):
            w.new_project()
            w.set_project(replace(w.project, notes=(Note(0., 4., 72),)))
            video = write_test_video(Path(folder) / 'batch.avi', frames=361, width=160, height=120)
            change_rate(48000)
            for mode, seconds, paint_x in [('Brush', 8., 58), ('Brush', 9., 64), ('Brightness', 10., None)]:
                tracer = open_add(video, seconds, mode)
                try:
                    tracer.tracer_auto_detail.setChecked(False)
                    tracer.tracer_points.setValue(256)
                    if paint_x is not None:
                        tracer.seek_frame(0)
                        tracer.wait_idle()
                        tracer.apply_paint([(paint_x, 60), (paint_x + 8, 64)])
                        tracer.wait_idle()
                    tracer.tracer_bake.click()
                    tracer.wait_idle(30)
                    assert tracer.tracer_status.text() == 'Baked.', tracer.tracer_status.text()
                finally:
                    close_tracer()
            original = tuple(s.trace for s in w.scene.settings.shapes)
            assert len(original) == 3 and sum(t.settings.brush is not None for t in original) == 2, 'wrong batch fixture'
            w.set_project(replace(w.project, loop=True, loop_end=4.))
            w.performance_action.setChecked(True)
            hud = w.performance_hud.values['Underruns']
            for rate in (48000, 96000):
                change_rate(rate)
                menu, batch = open_batch()
                rows = batch.batch_list
                seen = set()
                set_status = batch._status

                def observe(index, status):
                    set_status(index, status)
                    if rows.topLevelItem(index).text(5).startswith('Working '):
                        seen.add(index)

                batch._status = observe
                w.seek_song(0.)
                try:
                    with PlaybackCapture(w) as capture:
                        w.start_song(count_in=0)
                        assert wait_until(lambda: len(capture.blocks) >= 5, 4000), w.audio.error
                        assert w.audio.sample_rate == rate, w.audio.sample_rate
                        before = len(capture.blocks)
                        batch.batch_bake.click()
                        assert wait_until(lambda: not batch.running, 35000), 'batch did not finish'
                        assert len(capture.blocks) > before, 'no playback blocks during batch'
                        assert capture.underruns == 0, f'{rate} Hz: {capture.underruns} underruns'
                        w.last_status = 0
                        w.housekeeping(display=False)
                        assert hud.text() == '0', f'{rate} Hz Performance HUD: {hud.text()}'
                    assert seen == {0, 1, 2}, seen
                    statuses = [rows.topLevelItem(i).text(5) for i in range(3)]
                    assert statuses == ['Baked'] * 3, statuses
                    updated = tuple(s.trace for s in w.scene.settings.shapes)
                    assert len(updated) == 3, 'batch changed object count'
                    for old, new in zip(original, updated):
                        assert new != old, 'trace did not change'
                        assert new.settings.smoothing == smoothing_value('Medium', new.fps), new.settings.smoothing
                        assert abs(new.settings.points - (183 if rate == 48000 else 367)) <= 1, new.settings.points
                    w.stop_song()
                    assert w.history.undo_label == 'Rebake video traces', w.history.undo_label
                    w.undo()
                    assert tuple(s.trace for s in w.scene.settings.shapes) == original, 'Undo did not restore all three traces'
                finally:
                    w.stop_song()
                    batch.close()
                    menu.deleteLater()
            menu, batch = open_batch()
            entered = Event()
            release = Event()
            bake = trace_batch_window.bake_in_process
            calls = []

            def pause_second(job, **kwargs):
                calls.append(job)
                if len(calls) == 2:
                    entered.set()
                    assert release.wait(20), 'second bake was never released'
                return bake(job, **kwargs)

            try:
                with patch.object(trace_batch_window, 'bake_in_process', pause_second):
                    batch.batch_bake.click()
                    try:
                        assert wait_until(lambda: entered.is_set() and
                                          batch.batch_list.topLevelItem(0).text(5) == 'Baked', 15000), 'second bake did not start'
                        batch.batch_cancel.click()
                    finally:
                        release.set()
                    assert wait_until(lambda: not batch.running, 20000), 'canceled batch did not stop'
                partial = tuple(s.trace for s in w.scene.settings.shapes)
                assert partial[0] != original[0] and partial[1:] == original[1:], 'Cancel did not preserve only the completed trace'
                statuses = [batch.batch_list.topLevelItem(i).text(5) for i in range(3)]
                assert statuses == ['Baked', 'Cancelled', 'Cancelled'], statuses
            finally:
                batch.close()
                menu.deleteLater()
            for rate in (48000, 96000):
                verify_pacing(rate)
    finally:
        close_tracer()
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
