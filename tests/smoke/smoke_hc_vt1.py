import _path
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from _handcheck import PlaybackCapture, StallProbe, check, finish, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q, video_export
from phosphor.engine import video_trace
from phosphor.engine.composition import empty_settings
from phosphor.engine.trace_geometry import TraceSettings, bake_frames
from tests.fixtures.video_frames import moving_shapes
from video_fixture import write_test_video

q.configure_graphics()
QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
app = QApplication([])

with TemporaryDirectory() as folder, \
     patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
    root = Path(folder)
    store = root / 'cache'
    original_store = video_trace.store_dir
    video_trace.store_dir = lambda: store
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.confirm_save = lambda *args: True
    errors = []
    w.error = lambda error: errors.append(str(error))
    w.audio.device = SimulatedDevice(48000)
    w.show()
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(0)

    def close_tracer():
        if getattr(w, 'video_tracer', None) is not None:
            w.video_tracer.dispose()
            app.processEvents()

    def play_trace():
        assert w.scene.shape.trace.model.animation is not None, 'playback has no animation'
        assert w.scene.shape.trace.model.animation.count > 1, 'only one frame available'
        with PlaybackCapture(w) as capture:
            w.play()
            try:
                assert wait_until(lambda: len(capture.blocks) >= 5 or bool(w.audio.error), 4000)
                assert not w.audio.error, w.audio.error
                assert len(capture.blocks) >= 5 and np.ptp(capture.samples(), axis=0).max() > .01
            finally:
                w.audio.stop()

    def scene_fixture(directory, video):
        directory.mkdir()
        scene = directory / 'trace.scene.json'
        settings = TraceSettings(points=256, max_strokes=2)
        model = bake_frames(moving_shapes(31, 96, 64), 30., settings)
        trace = video_trace.make_trace(str(video), video.name, video.stat().st_size,
                                       '', 0., 1., 30., settings, model)
        w.scene.settings = empty_settings()
        w.scene.add_trace(trace)
        w.sandbox_scene.save(scene)
        w.reset_scene_history()
        w.sync()
        return scene, model

    try:
        with check('vt1-04'):
            assert video_export.find_ffmpeg(), 'ffmpeg is required for the Video Tracer fixture'
            path = write_test_video(root / 'minute.avi', frames=1801, width=96, height=64)
            w.pick_video_file = lambda *args: str(path)
            w.add_object(q.VIDEO_TRACE_OBJECT)
            tracer = w.video_tracer
            try:
                tracer.wait_idle()
                tracer.tracer_out.setValue(60.)
                tracer.tracer_rate.setCurrentText('30 fps')
                tracer.tracer_mask.setCurrentText('Brightness')
                tracer.tracer_work_size.setCurrentIndex(0)
                tracer.tracer_auto_detail.setChecked(False)
                tracer.tracer_points.setValue(1600)
                tracer.wait_idle(55)
                assert tracer.session.count == 1801 and tracer.session.fps == 30
                assert '1,552' in tracer.budget.text(), tracer.budget.text()
                assert not tracer.tracer_bake.isEnabled()
                tracer.tracer_points.setValue(1550)
                assert tracer.tracer_bake.isEnabled()
                progress = []

                def observe():
                    label = tracer.tracer_track.text()
                    if tracer.isVisible() and label.startswith('Bake '):
                        progress.append(label)

                timer = QTimer()
                timer.timeout.connect(observe)
                timer.start(10)
                try:
                    with StallProbe(app) as stall:
                        tracer.tracer_bake.click()
                        assert tracer.tracer_status.text() == 'Baking…'
                        assert wait_until(lambda: not tracer._baking, 85000), tracer.tracer_status.text()
                finally:
                    timer.stop()
                assert progress, 'no visible frame progress during bake'
                assert stall.longest_ms <= 250, f'{stall.longest_ms:.1f} ms GUI timer gap'
                assert tracer.bake_pid is not None and tracer.bake_pid != os.getpid()
                assert w.scene.shape.trace.model.animation.count == 1801
                assert w.scene.shape.trace.settings.points == 1550
            finally:
                close_tracer()

        with check('vt1-05'):
            assert video_export.find_ffmpeg(), 'ffmpeg required to verify the rebake'
            source = write_test_video(root / 'source.avi', width=320, height=180)
            original, model = scene_fixture(root / 'original', source)
            moved = root / 'moved' / original.name
            moved.parent.mkdir()
            original.rename(moved)
            video_trace.traces_folder(original).rename(video_trace.traces_folder(moved))
            video_trace.clear_cache()
            w.open_scene_path(moved)
            assert w.sandbox_scene.path == moved, ('relocated scene did not open', errors)
            play_trace()
            renamed = source.rename(root / 'renamed.avi')
            video_trace.clear_cache()
            w.open_scene_path(moved)
            assert 'Video not found' in w.trace_state.text(), repr(w.trace_state.text())
            play_trace()
            bare = root / 'bare' / original.name
            bare.parent.mkdir()
            moved.rename(bare)
            # A fresh profile has neither the in-memory bake nor the autosave copy
            # that opening a scene with its sidecar writes to the user store.
            store = root / 'fresh-cache'
            video_trace.clear_cache()
            w.open_scene_path(bare)
            trace = w.scene.shape.trace
            assert trace.missing_bake and trace.model.animation is None, 'missing bake resolved from another folder'
            np.testing.assert_allclose(trace.model.vertices, model.vertices, atol=1e-6)
            assert 'Bake missing: showing the first frame' in w.trace_state.text(), w.trace_state.text()
            w.ask = lambda *args: True
            w.pick_video_file = lambda *args: str(renamed)
            w.trace_locate.click()
            assert w.scene.shape.trace.path == str(renamed)
            w.trace_edit.click()
            tracer = w.video_tracer
            try:
                tracer.wait_idle()
                tracer.tracer_bake.click()
                tracer.wait_idle(45)
                assert not w.scene.shape.trace.missing_bake, tracer.tracer_status.text()
                assert not w.trace_state.text(), w.trace_state.text()
                play_trace()
            finally:
                close_tracer()

        with check('vt1-07'):
            source = write_test_video(root / 'elsewhere.avi', width=160, height=120)
            scene, _ = scene_fixture(root / 'elsewhere', source)
            messages = []
            timer = QTimer()

            def inspect_message():
                popup = app.activeModalWidget()
                if isinstance(popup, QMessageBox):
                    messages.append(popup.text())
                    popup.accept()

            timer.timeout.connect(inspect_message)
            timer.start(10)
            try:
                with patch.object(video_export, 'find_ffmpeg', return_value=None):
                    next(a for a in w.add_button.menu().actions() if a.text() == 'Video trace…').trigger()
                    assert getattr(w, 'video_tracer', None) is None
                    assert len(messages) == 1 and 'ffmpeg.org/download' in messages[0]
                    assert 'Preferences > Export > ffmpeg location' in messages[0]
                    video_trace.clear_cache()
                    w.open_scene_path(scene)
                    play_trace()
            finally:
                timer.stop()
    finally:
        close_tracer()
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
        video_trace.store_dir = original_store
finish()
