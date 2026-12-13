"""Native batch menu, child bakes, Undo, cancellation and busy-tracer smoke."""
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

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from phosphor.editor import qt_app as q, trace_batch_window as batch_ui, video_export
from phosphor.engine import trace_batch, trace_budget, video_trace
from phosphor.engine.trace_bake import bake_in_process
from phosphor.engine.trace_geometry import TraceSettings
from phosphor.engine.video_decode import frame_total, probe


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.ask = lambda *args: True
w.warn = lambda *args: (_ for _ in ()).throw(AssertionError(str(args)))
w.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
w.show()
original_store = video_trace.store_dir
original_bake = batch_ui.bake_in_process
watch = QTimer()
steps = []
real_undo_step = w.undo_step
def undo_step(label):
    steps.append(label)
    return real_undo_step(label)
w.undo_step = undo_step


def open_batch():
    w.shape_list.clearSelection()  # Clicking a non-selected trace chooses just that row.
    # Select all to exercise the actual multi-row menu path.
    for row in range(len(w.scene.settings.shapes)): w.shape_list.item(row).setSelected(True)
    menu = w.build_object_menu(0)
    action = next(action for action in menu.actions() if action.objectName() == 'rebake_traces_action')
    assert action.isVisible()
    action.trigger()
    assert w.trace_batch.isVisible()
    return w.trace_batch


try:
    ffmpeg = video_export.find_ffmpeg()
    if ffmpeg is None:
        print('FFmpeg not found: batch rebake smoke skipped.')
    else:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary); video = folder/'moving-disc.avi'
            video_trace.store_dir = lambda: folder/'bakes'
            subprocess.run([str(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
                '-f', 'lavfi', '-i', "nullsrc=s=160x120:r=30,geq=lum='if(lt((X-40-20*T)^2+(Y-60)^2,400),255,0)':cb=128:cr=128",
                '-t', '2', '-c:v', 'mjpeg', '-threads', '1', str(video)], check=True,
                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            scratch_before = set(Path(tempfile.gettempdir()).glob('phosphor-trace-cancel-*'))
            info = probe(ffmpeg, str(video))
            # Real threshold child bakes also work when OpenCV is absent.
            for fps in (15., 30.):
                recipe = SimpleNamespace(path=str(video), fingerprint='', start=0., end=2., fps=fps,
                                         settings=TraceSettings(points=256, max_strokes=4))
                job = trace_batch.batch_job(recipe, recipe.settings, ffmpeg, video_trace.store_dir(), info)
                w.scene.add_trace(bake_in_process(job))
            w.sync()
            smart_row = None
            smart_skip = ''
            try: import cv2  # noqa: F401
            except ImportError:
                print('OpenCV not found: brush and busy-tracer assertions skipped.')
                has_cv2 = False
            else:
                has_cv2 = True
                w.pick_video_file = lambda *args, **kwargs: str(video)
                w.add_object(q.VIDEO_TRACE_OBJECT)
                tracer = w.video_tracer; assert tracer.wait_idle(90)
                tracer.tracer_out.setValue(2.); assert tracer.wait_idle(90)
                tracer.seek_frame(0); assert tracer.wait_idle(90)
                tracer.apply_wand((40, 60)); assert tracer.wait_idle(90)
                assert tracer.session.mask_at(0).any()
                tracer.bake(); assert tracer.wait_idle(90)
                assert w.scene.shape.trace.settings.brush is not None
                brush_row = len(w.scene.settings.shapes)-1
                trace = w.scene.shape.trace
                tracer.close(); app.processEvents()
                from phosphor.engine import trace_ai
                smart = replace(trace, settings=replace(trace.settings,
                    brush=replace(trace.settings.brush, tracker='sam2-half')))
                smart_row = len(w.scene.settings.shapes)
                w.scene.add_trace(smart); w.sync()
                if not (trace_ai.runtime_available() and trace_ai.installed(('track-half',))):
                    smart_skip = trace_batch.smart_reason('sam2-half')
                    assert smart_skip
            originals = tuple(shape.trace for shape in w.scene.settings.shapes)
            batch = open_batch()
            batch.batch_smoothing.setCurrentText('Strong'); batch.batch_detail.setCurrentText('Auto')
            steps.clear()
            batch.batch_bake.click(); assert batch.wait_idle(180)
            assert steps == ['Rebake video traces'], steps
            updated = tuple(shape.trace for shape in w.scene.settings.shapes)
            assert len(updated) == len(originals)
            rate = w.audio.expected_rate() or w.audio.sample_rate or 48000
            note_range = trace_budget.sandbox_range(w.scene.settings)
            for row, (old, new) in enumerate(zip(originals, updated)):
                if row == smart_row and smart_skip:
                    assert new is old
                    continue
                assert new is not old and new != old
                assert new.settings.smoothing == trace_budget.smoothing_value('Strong', new.fps)
                assert new.settings.points == trace_budget.auto_points(rate, note_range.top_hz,
                    frame_total(new.start, new.end, new.fps), new.settings.max_strokes)
            rebaked = len(originals)-bool(smart_skip)
            assert batch.batch_status.text().startswith(f'{rebaked} traces rebaked;')
            if smart_row is not None:
                status = batch.batch_list.topLevelItem(smart_row).text(5)
                if smart_skip:
                    assert status == smart_skip, status
                    assert smart_skip in batch.batch_status.text()
                    print(f'Smart track batch skipped: {smart_skip}')
                else:
                    assert status == 'Baked', status
                    assert updated[smart_row].settings.brush.tracker == 'sam2-half'
                    # Same recipe and settings as the flow twin except the tracker: Smart track really ran.
                    assert updated[smart_row].key != updated[brush_row].key
                    print('Smart track batch rebake passed.')
            # One Undo restores every original; one Redo restores every completed bake.
            w.undo(); assert tuple(shape.trace for shape in w.scene.settings.shapes) == originals
            w.redo(); assert tuple(shape.trace for shape in w.scene.settings.shapes) == updated
            w.undo()
            assert set(Path(tempfile.gettempdir()).glob('phosphor-trace-cancel-*')) == scratch_before
            batch.close(); app.processEvents()

            # Pause entry to the second real bake until the GUI has consumed the first result.
            release = threading.Event(); entered = threading.Event(); calls = []
            def gated_bake(job, progress=None, cancel=None):
                calls.append(job)
                if len(calls) == 2:
                    entered.set()
                    assert release.wait(20), 'GUI did not cancel the second bake'
                return original_bake(job, progress=progress, cancel=cancel)
            batch_ui.bake_in_process = gated_bake
            batch = open_batch()
            def cancel_second():
                if entered.is_set() and batch._results:
                    batch.cancel(); release.set(); watch.stop()
            watch.setInterval(10); watch.timeout.connect(cancel_second); watch.start()
            # Keeping each recipe would rebake an identical (equal) trace; Medium makes the change visible.
            batch.batch_smoothing.setCurrentText('Medium')
            steps.clear()
            batch.batch_bake.click(); assert batch.wait_idle(180)
            assert steps == ['Rebake video traces'], steps
            partial = tuple(shape.trace for shape in w.scene.settings.shapes)
            assert partial[0] != originals[0] and partial[1:] == originals[1:]
            assert any(batch.batch_list.topLevelItem(i).text(5) == 'Cancelled' for i in range(len(originals)))
            w.undo(); assert tuple(shape.trace for shape in w.scene.settings.shapes) == originals
            assert set(Path(tempfile.gettempdir()).glob('phosphor-trace-cancel-*')) == scratch_before
            batch_ui.bake_in_process = original_bake
            batch.close(); app.processEvents()
            if has_cv2:
                # Unbaked work is brush work (VT2): wand the flow brush trace on its first frame.
                tracer = w.open_video_tracer(row=brush_row); assert tracer.wait_idle(90)
                tracer.seek_frame(0); assert tracer.wait_idle(90)
                tracer.apply_wand((60, 60)); assert tracer.wait_idle(90)
                assert tracer.unbaked_work
                batch = open_batch()
                statuses = [batch.batch_list.topLevelItem(i).text(5) for i in range(len(originals))]
                assert statuses[brush_row] == 'open in the Video Tracer', statuses
                assert all(status == 'Ready' for status in statuses[:brush_row]), statuses
                assert statuses[smart_row] == (smart_skip or 'Ready'), statuses
                batch.close(); tracer.close(); app.processEvents()
        print('Batch rebake menu, presets, Auto, Undo, cancellation and cleanup passed.')
finally:
    watch.stop(); batch_ui.bake_in_process = original_bake
    video_trace.store_dir = original_store
    w.timer.stop(); w.shutdown_audio(); w.release_views()
    w.force_close = True; w.close(); app.processEvents()
