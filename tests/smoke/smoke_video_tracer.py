"""Video Tracer workflow, tracking, audio and cache lifetime (--headless supported)."""
import _path  # noqa: F401
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from phosphor.editor import qt_app as q, video_export
from phosphor.engine import video_trace, trace_ai
from phosphor.engine.trace_geometry import bake_frames
from phosphor.engine.trace_budget import smoothing_value
from phosphor.engine.video_decode import decode_frames, frame_total, working_size


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
w.warn = lambda *args: (_ for _ in ()).throw(AssertionError(str(args)))
w.ask = lambda *args: True
w.show()
original_store = video_trace.store_dir


def idle(tracer, timeout=90):
    assert tracer.wait_idle(timeout)
    # Worker exceptions are shown as status; assertions below also verify their actual output.
    assert not tracer.workers.busy('bake')


def open_add(video):
    w.pick_video_file = lambda *args, **kwargs: str(video)
    count = len(w.scene.settings.shapes)
    w.add_object(q.VIDEO_TRACE_OBJECT)
    tracer = w.video_tracer
    assert tracer.isVisible() and tracer.target.mode == 'add'
    for name in ('tracer_smart', 'tracer_tracker'):
        assert hasattr(tracer, name) == trace_ai.runtime_available()
        assert bool(tracer.findChildren(QWidget, name)) == trace_ai.runtime_available()
    assert len(w.scene.settings.shapes) == count  # Opening alone never edits the scene.
    idle(tracer)
    tracer.tracer_out.setValue(1.)
    tracer.tracer_auto_detail.setChecked(False)
    tracer.tracer_points.setValue(256); tracer.tracer_strokes.setValue(4)
    idle(tracer)
    return tracer


try:
    ffmpeg = video_export.find_ffmpeg()
    if ffmpeg is None:
        print('FFmpeg not found: Video Tracer video, tracking and audio parts skipped.')
    else:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            video_trace.store_dir = lambda: folder/'bakes'
            video = folder/'colour-and-sound.avi'
            subprocess.run([str(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
                '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=30',
                '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '2', '-shortest',
                '-c:v', 'mjpeg', '-threads', '1', '-c:a', 'pcm_s16le', str(video)],
                check=True, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            tracer = open_add(video)
            tracer.tracer_smoothing_preset.setCurrentText('Strong')
            assert abs(tracer.tracer_smoothing.value() - smoothing_value('Strong', tracer.session.fps)*100) < .01
            assert not tracer.tracer_smoothing.isEnabled()
            tracer.tracer_smoothing_preset.setCurrentText('Off')
            tracer.tracer_auto_detail.setChecked(True)
            assert not tracer.tracer_points.isEnabled()
            tracer.tracer_auto_detail.setChecked(False)
            tracer.tracer_points.setValue(256)
            assert not tracer.tracer_fill_holes.isChecked()
            assert not tracer.tracer_sound.isEnabled()
            tracer.seek_frame(0); idle(tracer)
            tracer.apply_wand((80, 35)); idle(tracer)
            assert tracer.session.mask_at(0).any()
            assert len(tracer.session.key_frames()) == 1
            assert all(tracer.session.state(i) in ('key', 'tracked', 'low') for i in range(tracer.session.count))
            assert any(tracer.scope_preview.strokes)
            assert tracer.unbaked_work
            cache_file = Path(tracer.cache.path); assert cache_file.is_file()
            # A queued stroke immediately before Bake must land before the bake snapshots keys.
            tracer.seek_frame(1); idle(tracer)
            tracer.apply_paint([(90, 40), (94, 43)])
            cache, workers = tracer.cache, tracer.workers
            release = threading.Event()
            tracer.workers.submit('track', lambda cancel: release.wait(1))
            threading.Timer(.25, release.set).start()
            tracer._draining_tools = True
            assert not tracer._drain_tools()
            tracer._draining_tools = False
            tracer.bake()
            assert tracer.cache is cache and tracer.workers is workers
            assert tracer.tracer_status.text() == 'Baking…'
            idle(tracer)
            assert tracer.bake_pid is not None and tracer.bake_pid != os.getpid()
            assert len(w.scene.settings.shapes) == 1
            first = w.scene.shape.trace
            assert len(first.settings.brush.keyframes) == 2
            assert first.model.animation.count == frame_total(0., 1., first.fps)
            assert tracer.target.mode == 'update'
            w.undo(); assert len(w.scene.settings.shapes) == 0
            w.redo(); assert len(w.scene.settings.shapes) == 1
            tracer.close(); app.processEvents(); assert not cache_file.exists()

            # Use the real Objects list signal, without patching any Qt class method.
            item = w.shape_list.item(0)
            w.shape_list.itemDoubleClicked.emit(item)
            tracer = w.video_tracer; idle(tracer)
            assert tracer.target.mode == 'update'
            assert len(tracer.session.key_frames()) == 2
            assert not tracer.tracer_sound.isChecked()
            tracer.seek_frame(15); idle(tracer)
            tracer.apply_wand((140, 100)); idle(tracer)
            assert len(tracer.session.key_frames()) == 3
            assert all(tracer.session.state(i) != 'none' for i in range(tracer.session.count))
            tracer.bake(); idle(tracer)
            second = w.scene.shape.trace
            assert second is not first and len(second.settings.brush.keyframes) == 3
            # Exactly one scene Undo returns to the complete previous trace.
            w.undo(); assert len(w.scene.shape.trace.settings.brush.keyframes) == 2
            w.redo(); assert len(w.scene.shape.trace.settings.brush.keyframes) == 3

            # Brightness keeps the exact VT1 gray decode/bake input and has no brush recipe.
            tracer.tracer_mask.setCurrentText('Brightness')
            assert tracer.tracer_threshold.isVisible() and tracer.tracer_invert.isVisible()
            tracer.tracer_in.setFocus(); app.processEvents()
            edit = tracer.tracer_in.lineEdit(); edit.setCursorPosition(1)
            current = tracer.current
            QTest.keyClick(edit, Qt.Key.Key_Right)
            assert edit.cursorPosition() == 2 and tracer.current == current
            QTest.keyClick(edit, Qt.Key.Key_Left)
            assert edit.cursorPosition() == 1 and tracer.current == current
            tracer.frame_view.setFocus(); app.processEvents()
            tracer.tracer_fill_holes.setChecked(True)
            tracer.tracer_threshold.setValue(50.)
            idle(tracer); tracer.bake(); idle(tracer)
            threshold = w.scene.shape.trace
            assert threshold.settings.brush is None
            gray = decode_frames(ffmpeg, str(video), threshold.start, threshold.end, threshold.fps,
                                 working_size(tracer.info, threshold.settings.work_size))
            expected = bake_frames(gray, threshold.fps, threshold.settings, name=threshold.model.name)
            np.testing.assert_array_equal(expected.animation.frames,
                                          threshold.model.animation.frames)

            # Settings wrap at the minimum supported content width, also under --scale 1.5.
            tracer.resize(1000, 700); QTest.qWait(100)
            assert tracer.settings_area.horizontalScrollBar().maximum() == 0
            assert tracer.settings_area.widget().width() <= tracer.settings_area.viewport().width()
            cache_file = Path(tracer.cache.path); tracer.close(); app.processEvents()
            assert not cache_file.exists()

            # A missing-input Replace opens the tracer without changing the Cube yet.
            w.add_object('Cube'); row = w.scene.selected
            assert not w.replace_objects([row], q.VIDEO_TRACE_OBJECT)
            assert w.scene.settings.shapes[row].solid == 'Cube'
            tracer = w.video_tracer; idle(tracer)
            assert tracer.target.mode == 'replace'
            tracer.tracer_out.setValue(1.); tracer.tracer_mask.setCurrentText('Brightness')
            idle(tracer); tracer.bake(); idle(tracer)
            assert w.scene.settings.shapes[row].solid == q.VIDEO_TRACE_OBJECT
            assert tracer.target.mode == 'update'
            tracer.close(); app.processEvents()

            # Composer audio extraction lands through the real instance import hook at the captured playhead.
            w.set_workspace('Composer')
            tracer = open_add(video)
            tracer.tracer_mask.setCurrentText('Brightness'); idle(tracer)
            assert tracer.tracer_sound.isEnabled()
            tracer.tracer_sound.setChecked(True)
            w.playhead = .25
            expected_beat = float(w.project.beats(w.playhead))
            imports = []; real_import = w.add_audio_clip_files
            def import_audio(paths, beat=None, track=None):
                result = real_import(paths, beat=beat, track=track)
                imports.append((paths, beat, result)); return result
            w.add_audio_clip_files = import_audio
            before_project = w.project
            tracer.bake(); idle(tracer)
            assert len(imports) == 1 and imports[0][2]
            assert imports[0][1] == expected_beat
            assert Path(imports[0][0][0]).is_file() and Path(imports[0][0][0]).suffix == '.flac'
            assert w.project is not before_project
            w.add_audio_clip_files = real_import

            # Composer Undo rebuilds Scene; Update must still resolve the trace in this clip.
            before_count = len(w.scene.settings.shapes)
            with w.undo_step('Temporary object'):
                w.scene.add('Cube'); w.sync()
            w.undo()
            assert tracer.target.mode == 'update'
            prompts = []
            w.ask = lambda title, text: prompts.append((title, text)) or True
            tracer.bake(); idle(tracer)
            assert len(w.scene.settings.shapes) == before_count and not prompts

            # Delete its target while the non-modal window is open; accepting adds it back.
            with w.undo_step('Delete object'):
                w.scene.settings = replace(w.scene.settings, shapes=())
                w.scene.selected = 0; w.sync()
            prompts = []
            w.ask = lambda title, text: prompts.append((title, text)) or True
            tracer.bake(); idle(tracer)
            assert len(w.scene.settings.shapes) == 1
            assert any('no longer in this scene' in text for _, text in prompts)
            assert tracer.target.mode == 'update'
            # Outside keys must not erase bake success, tool errors or validation text.
            tracer.seek_frame(tracer.session.count-1); idle(tracer)
            tracer.tracer_mask.setCurrentText('Brush'); idle(tracer)
            tracer.apply_wand((80, 35)); idle(tracer)
            tracer.tracer_out.setValue(.5); idle(tracer)
            assert tracer.session.outside_count() > 0
            for status in ('Baking…', 'Baked.', 'Paint a rough mask first.',
                           'Wait for the brush tool to finish.', 'Invalid crop.'):
                tracer.tracer_status.setText(status)
                tracer._poll(); tracer._poll()
                assert tracer.tracer_status.text() == status
            cache_file = Path(tracer.cache.path)
            tracer.close(); app.processEvents(); assert not cache_file.exists()
finally:
    video_trace.store_dir = original_store
    w.timer.stop(); w.shutdown_audio(); w.release_views()
    w.force_close = True; w.close(); app.processEvents()
print('Video Tracer brush, tracking, preview, bake, update, brightness, replace, audio and cleanup passed.')
