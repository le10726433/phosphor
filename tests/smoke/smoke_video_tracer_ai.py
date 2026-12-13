"""Optional Smart select and Smart track workflow (--headless supported)."""
import _path  # noqa: F401
import os
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from phosphor.engine import trace_ai

if not trace_ai.runtime_available():
    print('ONNX Runtime not installed: AI pack smoke skipped.')
    sys.exit(0)

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from phosphor.editor import qt_app as q, video_export
from phosphor.engine import video_trace
from phosphor.storage import app_files

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
w.warn = lambda *args: (_ for _ in ()).throw(AssertionError(str(args)))
w.ask = lambda *args: True
w.show()
original_store = video_trace.store_dir


def idle(tracer, timeout=180):
    assert tracer.wait_idle(timeout)
    assert not tracer.workers.busy('bake')


def disc(i):
    y, x = np.ogrid[:240, :360]
    return (x-(100+3*i))**2+(y-120)**2 <= 40**2


def iou(mask, truth):
    assert mask is not None
    return np.count_nonzero(mask & truth)/np.count_nonzero(mask | truth)


try:
    ffmpeg = video_export.find_ffmpeg()
    if ffmpeg is None:
        print('FFmpeg not found: Video Tracer AI parts skipped.')
    else:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            video_trace.store_dir = lambda: folder/'bakes'
            video = folder/'disc.avi'
            frames = np.zeros((30, 240, 360, 3), np.uint8)
            for i in range(30): frames[i][disc(i)] = 255
            subprocess.run([str(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
                '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '360x240', '-r', '30', '-i', 'pipe:0',
                '-t', '1', '-c:v', 'mjpeg', '-threads', '1', str(video)], input=frames.tobytes(),
                check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            w.pick_video_file = lambda *args, **kwargs: str(video)
            w.add_object(q.VIDEO_TRACE_OBJECT)
            tracer = w.video_tracer; idle(tracer)
            tracer.tracer_work_size.setCurrentIndex(tracer.tracer_work_size.findData(360))
            tracer.tracer_out.setValue(1.)
            tracer.tracer_points.setValue(256); tracer.tracer_strokes.setValue(4)
            idle(tracer)
            dialogs = []
            real_dialog = w.run_dialog
            def reject(box):
                assert box.objectName() == 'tracer_ai_consent'
                dialogs.append((box.text(), box.detailedText()))
                box.button(QMessageBox.StandardButton.Cancel).click()
                return QDialog.DialogCode.Rejected
            w.run_dialog = reject
            with mock.patch.object(trace_ai, 'installed', return_value=False), \
                    mock.patch.object(trace_ai, 'download') as download:
                tracer.tracer_smart.click()
                assert len(dialogs) == 1
                text, details = dialogs[0]
                assert trace_ai.model_host() in text
                assert 'select' in text and 'track-half' not in text and 'track-full' not in text
                assert f'{trace_ai.PART_BYTES['select']/1e6:.0f} MB' in text
                assert 'Apache License' in details
                download.assert_not_called()
                assert trace_ai.current_download() is None
                assert tracer.tracer_brush.isChecked()
                tracer.tracer_wand.click()
                tracer.seek_frame(0); idle(tracer)
                tracer.apply_wand((100, 120)); idle(tracer)
                assert tracer.session.state(1) in ('tracked', 'low')
                tracked = tracer.session.mask_at(1).copy()
                tracer.tracer_tracker.setCurrentIndex(tracer.tracer_tracker.findData('smart'))
                assert len(dialogs) == 2
                assert tracer.tracer_wand.isChecked()
                assert tracer.tracer_tracker.currentData() == 'flow'
                assert tracer.session.state(1) in ('tracked', 'low')
                np.testing.assert_array_equal(tracer.session.mask_at(1), tracked)
                download.assert_not_called()
                # Changing precision asks for only that track graph set and restores on decline.
                with mock.patch.object(trace_ai, 'installed', return_value=True):
                    tracer.tracer_tracker.setCurrentIndex(tracer.tracer_tracker.findData('smart'))
                previous = tracer.tracer_precision.currentData()
                precision = 'half' if previous == 'full' else 'full'
                tracer.tracer_precision.setCurrentIndex(tracer.tracer_precision.findData(precision))
                assert len(dialogs) == 3
                assert trace_ai.track_part(precision) in dialogs[-1][0]
                assert 'select (' not in dialogs[-1][0]
                assert tracer.tracer_precision.currentData() == previous
                tracer.tracer_tracker.setCurrentIndex(tracer.tracer_tracker.findData('flow'))
            w.run_dialog = real_dialog
            if not trace_ai.installed(('select', 'track-half', 'track-full')):
                print('AI models not installed: Smart select and Smart track skipped.')
            else:
                tracer.seek_frame(0); idle(tracer)
                tracer.tracer_smart.click(); tracer.apply_wand((100, 120)); idle(tracer)
                assert tracer.session.state(0) == 'key'
                first = tracer.session.mask_at(0).copy()
                assert iou(first, disc(0)) > .8
                tracer.apply_wand((132, 120), True); idle(tracer)
                assert np.count_nonzero(tracer.session.mask_at(0)) < np.count_nonzero(first)
                assert len(tracer._smart[2]) == 2
                tracer.mask_undo(); idle(tracer)
                np.testing.assert_array_equal(tracer.session.mask_at(0), first)
                tracer.tracer_tracker.setCurrentIndex(tracer.tracer_tracker.findData('smart'))
                for precision in ('half', 'full'):
                    tracer.tracer_precision.setCurrentIndex(tracer.tracer_precision.findData(precision))
                    tracer.tracer_track.click(); idle(tracer)
                    assert np.mean([iou(tracer.session.mask_at(i), disc(i))
                                    for i in range(tracer.session.count)]) > .8
                tracer.tracer_brush.click(); tracer.apply_paint([(100, 120)]); idle(tracer)
                assert tracer.session.pending_segments()
                assert any(tracer.session.mask_at(i) is None for i in range(tracer.session.count))
                tracer.bake(); idle(tracer)
                assert w.scene.shape.solid == q.VIDEO_TRACE_OBJECT
                assert w.scene.shape.trace.settings.brush.tracker == 'sam2-full'
                document = folder/'smart.phosphor'
                app_files.atomic_json(document, app_files.scene_document(w.scene.settings, 'drawing', ''))
                assert json.loads(document.read_text(encoding='utf-8'))['version'] == app_files.SCENE_VERSION
                trace = w.scene.shape.trace
                tracer.close(); app.processEvents()
                w.open_video_tracer(row=w.scene.settings.shapes.index(w.scene.shape))  # Edit trace…
                tracer = w.video_tracer; idle(tracer)
                assert tracer.tracer_tracker.currentData() == 'smart'
                assert tracer.tracer_precision.currentData() == 'full'
                keys = tracer.session.key_frames()
                assert keys and tracer.session.pending_segments()
                assert all(tracer.session.state(i) == 'none'
                           for i in range(tracer.session.count) if i not in keys)
                tracer.tracer_track.click(); idle(tracer)
                assert not tracer.session.pending_segments()
                print('Video Tracer AI consent, Smart select, Smart track, bake and reopen passed.')
            tracer.close(); app.processEvents()
finally:
    video_trace.store_dir = original_store
    if w.video_tracer is not None:
        w.video_tracer.dispose(); app.processEvents()
    w.timer.stop(); w.shutdown_audio(); w.release_views()
    w.force_close = True; w.close(); app.processEvents()
