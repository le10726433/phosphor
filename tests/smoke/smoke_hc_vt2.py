import _path
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtWidgets import QApplication
from _handcheck import check, finish
from phosphor.editor import qt_app as q, video_export
from phosphor.engine import video_decode, video_trace
from phosphor.storage.audio_writer import soundfile
from video_fixture import write_test_video

q.configure_graphics()
app = QApplication([])


def extract_to_wav(executable, path, start, end, target, runner):
    # The existing smoke covers FLAC writing. Here the extraction request is
    # decoded to a temp WAV so we can verify the imported span and samples.
    requests.append((Path(path), start, end))
    pcm = subprocess.check_output([executable, '-v', 'error', '-nostdin',
                                   '-ss', str(start), '-i', path, '-t', str(end - start),
                                   '-vn', '-ac', '2', '-f', 'f32le', '-'])
    soundfile.write(target_wav, np.frombuffer(pcm, '<f4').reshape(-1, 2), 48000)


with TemporaryDirectory() as folder, \
     patch.object(video_trace, 'store_dir', lambda: Path(folder) / 'bakes'), \
     patch.object(video_decode, 'extract_audio', extract_to_wav), \
     patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
     patch.object(q, 'write_workspace', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    video = Path(folder) / 'silent.avi'
    target_wav = Path(folder) / 'trace-sound.wav'
    requests = []
    errors = []
    w.error = lambda error: errors.append(str(error))
    w.show()

    def open_tracer(source=None):
        assert video_export.find_ffmpeg(), 'ffmpeg is required for the Video Tracer fixture'
        if not video.exists():
            write_test_video(video, frames=70, width=320, height=180)
        w.pick_video_file = lambda *args: str(source or video)
        w.add_object(q.VIDEO_TRACE_OBJECT)
        tracer = getattr(w, 'video_tracer', None)
        assert tracer is not None, 'Video Tracer did not open'
        tracer.wait_idle()
        tracer.tracer_out.setValue(2.)
        tracer.tracer_auto_detail.setChecked(False)
        tracer.tracer_points.setValue(256)
        tracer.wait_idle()
        return tracer

    def paint(tracer, frame, x):
        tracer.seek_frame(frame)
        tracer.wait_idle()
        tracer.apply_paint([(x, 90), (x + 8, 94)])
        tracer.wait_idle()

    def close_tracer():
        if getattr(w, 'video_tracer', None) is not None:
            w.video_tracer.dispose()
            app.processEvents()

    try:
        with check('vt2-02'):
            tracer = open_tracer()
            try:
                for frame, x in [(10, 122), (40, 155), (50, 167)]:
                    paint(tracer, frame, x)
                assert set(tracer.session.key_frames()) == {10, 40, 50}
                session = tracer.session
                before = {i: (session.state(i), session.mask_at(i))
                          for i in range(session.count) if i <= 10 or i >= 40}
                writes = []
                save = session.store

                def record(frame, mask, confidence, generation):
                    writes.append(frame)
                    return save(frame, mask, confidence, generation)

                session.store = record
                paint(tracer, 25, 150)
                assert session.state(25) == 'key'
                assert set(session.key_frames()) == {10, 25, 40, 50}
                assert set(writes) == set(range(11, 40)) - {25}, writes
                for i, (state, mask) in before.items():
                    assert session.state(i) == state
                    np.testing.assert_array_equal(session.mask_at(i), mask)
                assert all(session.mask_at(i).any() for i in range(10, 41))
            finally:
                close_tracer()

        with check('vt2-06'):
            tracer = open_tracer()
            try:
                paint(tracer, 0, 115)
                tracer.tracer_bake.click()
                tracer.wait_idle()
                assert tracer.tracer_bake.text() == 'Update object'
                assert w.scene.shape.trace.settings.brush.keyframes
                assert w.scene_history.undo_label == 'Add video trace'
                original = w.scene.shape.trace.settings.brush.keyframes
                w.undo()
                assert not w.scene.settings.shapes
                w.redo()
                paint(tracer, 0, 150)
                tracer.tracer_bake.click()
                tracer.wait_idle()
                assert w.scene_history.undo_label == 'Edit video trace'
                changed = w.scene.shape.trace.settings.brush.keyframes
                assert len(changed) == len(original) == 1
                assert changed[0] != original[0]
                w.undo()
                assert w.scene.shape.trace.settings.brush.keyframes == original
            finally:
                close_tracer()

        with check('vt2-08'):
            w.set_workspace('Composer')
            tracer = open_tracer()
            try:
                assert not tracer.tracer_sound.isEnabled()
                assert not tracer.tracer_sound.isChecked()
                assert 'no sound' in tracer.tracer_sound.text().lower()
                assert 'no sound' in tracer.tracer_sound.toolTip().lower()
            finally:
                close_tracer()

            ffmpeg = video_export.find_ffmpeg()
            source = Path(folder) / 'with-sound.avi'
            subprocess.run([ffmpeg, '-v', 'error', '-nostdin', '-i', str(video),
                            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
                            '-shortest', '-c:v', 'copy', '-c:a', 'pcm_s16le', str(source)], check=True)
            tracer = open_tracer(source)
            import_clips = w.add_audio_clip_files

            def import_wav(paths, beat=None, track=None):
                assert len(paths) == 1 and Path(paths[0]).suffix == '.flac'
                return import_clips([str(target_wav)], beat=beat, track=track)

            w.add_audio_clip_files = import_wav
            try:
                tracer.tracer_mask.setCurrentText('Brightness')
                tracer.tracer_in.setValue(.5)
                tracer.tracer_out.setValue(1.5)
                tracer.wait_idle()
                assert tracer.tracer_sound.isEnabled()
                tracer.tracer_sound.click()
                w.seek_song(.25)
                beat = float(w.project.beats(w.playhead))
                tracer.tracer_bake.click()
                tracer.wait_idle()
                trace = w.scene.shape.trace
                assert requests == [(source, trace.start, trace.end)], requests
                assert (trace.start, trace.end) == (.5, 1.5)
                assert len(w.project.audio_clips) == 1
                clip = w.project.audio_clips[0]
                assert (clip.start, clip.offset, clip.duration) == (beat, 0., 1.), clip
                assert np.max(np.abs(soundfile.read(target_wav)[0])) > .05
                assert not tracer.tracer_sound.isChecked()
                tracer.tracer_bake.click()
                tracer.wait_idle()
                assert len(requests) == 1 and w.project.audio_clips == (clip,)
            finally:
                w.add_audio_clip_files = import_clips
                close_tracer()
                w.set_workspace('Sandbox')

        with check('vt2-11'):
            tracer = open_tracer()
            paint(tracer, 0, 115)
            assert tracer.unbaked_work
            prompts = []
            w.ask = lambda title, body: prompts.append((title, body)) or False

            def refuses(action, workspace):
                prompts.clear()
                errors.clear()
                action()
                assert len(prompts) == 1 and 'without baking' in prompts[0][1], prompts
                assert not errors, errors
                assert tracer.isVisible() and w.isVisible() and w.workspace == workspace
                assert tracer.unbaked_work

            for action in (tracer.close, lambda: w.open_scene_path(Path(folder) / 'other.scene.json'),
                           lambda: w.set_workspace('Composer'), w.close):
                refuses(action, 'Sandbox')
            close_tracer()
            w.set_workspace('Composer')
            tracer = open_tracer()
            paint(tracer, 0, 115)
            refuses(lambda: w.open_project_path(Path(folder) / 'other.project.json'), 'Composer')
    finally:
        close_tracer()
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
