"""Video trace object, inspector, playback, save and replace (--headless)."""
import _path  # noqa: F401
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication, QDialog
from PySide6.QtTest import QTest
from phosphor.editor import qt_app as q
from phosphor.editor import video_export
from phosphor.engine import video_trace
from phosphor.engine.trace_geometry import TraceSettings, bake_frames
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT, make_trace
from tests.fixtures.video_frames import moving_shapes
from video_fixture import write_test_video

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
w.warn = lambda *args: None
w.ask = lambda *args: False
w.show()
store_dir = video_trace.store_dir
try:
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        video_trace.store_dir = lambda: folder / 'bakes'
        try:
            # Prebaked: recipe, bake, inspector, playback and a scene round trip.
            settings = TraceSettings(points=256, max_strokes=2)
            model = bake_frames(moving_shapes(31, 96, 64), 30., settings)
            trace = make_trace('', 'shapes.mp4', 0, '', 0., 1., 30., settings, model)
            video_trace.write_bake(video_trace.store_dir(), trace.model)
            w.scene.add_trace(trace); w.sync(); w.commit_scene_history(force=True)
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(0)
            w.resize(1000, 700); QTest.qWait(100)
            assert w.trace_panel.isVisible()
            assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
            assert q.object_label(w.scene.shape).startswith('Video:')
            assert 'Video:' in w.shape_list.item(0).text()
            assert 'Video not found' in w.trace_state.text(), w.trace_state.text()
            w.scene_sections.setCurrentIndex(1); QTest.qWait(50)
            assert w.transform_panel.animation_box.isVisible()
            assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
            w.transform_panel.animation_fields['speed'].setValue(2.)
            w.commit_scene_history(force=True)
            assert w.scene.shape.animation.speed == 2.
            w.undo()
            assert w.scene.shape.animation.speed == 1.
            w.redo()
            assert w.scene.shape.animation.speed == 2.

            scene = folder / 'trace.scene.json'
            w.sandbox_scene.save(scene)
            bakes = video_trace.traces_folder(scene)
            assert (bakes / f'{trace.key}{video_trace.BAKE_SUFFIX}').is_file(), bakes
            video_trace.clear_cache()
            w.sandbox_scene.load(scene); w.reset_scene_history(); w.sync()
            loaded = w.scene.shape.trace
            assert loaded is not None and loaded.model.animation is not None
            assert loaded.model.animation.count == 31

            # Add flow through the non-modal Video Tracer and FFmpeg.
            if video_export.find_ffmpeg() is None:
                print('FFmpeg not found: Add flow skipped.')
            else:
                video = folder / 'ball.avi'
                write_test_video(video, frames=60, fps=30, width=320, height=180)
                w.pick_video_file = lambda *args, **kwargs: str(video)
                w.add_object(VIDEO_TRACE_OBJECT)
                tracer = w.video_tracer
                tracer.wait_idle(30)
                tracer.tracer_out.setValue(1.0)
                tracer.tracer_auto_detail.setChecked(False)
                tracer.tracer_points.setValue(300)
                tracer.tracer_strokes.setValue(4)
                tracer.tracer_mask.setCurrentText('Brightness')
                tracer.tracer_fill_holes.setChecked(True)
                tracer.wait_idle(30)
                tracer.bake(); tracer.wait_idle(60)
                added = w.scene.shape
                assert added.solid == VIDEO_TRACE_OBJECT and added.trace is not None
                assert added.trace.model.animation is not None
                assert added.trace.model.animation.count == 31
                assert len(added.trace.model.vertices) == 300
                tracer.close(); app.processEvents()

            # Replace parks the trace and brings it back without asking for a video again.
            calls = []
            w.run_dialog = lambda dialog: calls.append(dialog) or QDialog.DialogCode.Rejected
            w.pick_video_file = lambda *args, **kwargs: calls.append('picker') or ''
            assert w.replace_objects([0], 'Cube')
            assert w.scene.settings.shapes[0].solid == 'Cube'
            assert w.replace_objects([0], VIDEO_TRACE_OBJECT)
            assert w.scene.settings.shapes[0].solid == VIDEO_TRACE_OBJECT
            assert w.scene.settings.shapes[0].trace.model.animation is not None
            assert not calls, calls
        finally:
            video_trace.store_dir = store_dir
finally:
    w.timer.stop(); w.shutdown_audio(); w.release_views()
    w.force_close = True; w.close(); app.processEvents()
print('Video trace object, inspector, playback, save and replace passed.')
