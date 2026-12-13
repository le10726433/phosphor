import _path
import os
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit
from _handcheck import PlaybackCapture, check, finish, wait_until
from phosphor.audio.live_midi import mido_module
from phosphor.audio.midi_synth import MIDI_SOURCE, MidiSynth
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q, video_export
from phosphor.engine.composition import Clip, Note, Project, render_song, song_cycle
from phosphor.engine.signal_engine import render, select_signal
from phosphor.engine.transforms import Param, new_transform
from phosphor.engine.video_export import frame_ranges
from phosphor.storage.audio_writer import soundfile

q.configure_graphics()
QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
app = QApplication([])
rate = 48000


class HeadlessFrames:
    """Supply pixels offscreen so the real exporter can render and mux its audio."""

    nv12 = None
    notice = ''

    def __init__(self, preferences, width, height, fps, samples, rate, nv12=False, beam_at=None):
        self.beam_at = beam_at
        self.ranges = list(frame_ranges(len(samples), rate, fps))
        self.image = QImage(width, height, QImage.Format.Format_RGBA8888)
        self.image.fill(Qt.GlobalColor.black)

    def frame(self, index):
        return self.image

    def close(self):
        pass

with TemporaryDirectory() as folder, \
     patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
     patch.object(q, 'write_workspace', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.audio.device = SimulatedDevice(rate)
    w.audio.requested_rate = rate
    w.show()
    w.timer.stop()
    errors = []
    w.error = lambda error: errors.append(str(error))

    def compare(samples, expected, unsoloed, tolerance=2e-6):
        assert np.max(np.abs(expected)) > .01
        assert np.max(np.abs(expected - unsoloed)) > .05, 'fixture has no audible solo difference'
        np.testing.assert_allclose(samples, expected, atol=tolerance, rtol=0)

    def capture_blocks(action, ready):
        with PlaybackCapture(w) as capture:
            action()
            try:
                assert wait_until(lambda: ready(capture), 4000), w.audio.error
                return tuple(capture.blocks)
            finally:
                w.audio.stop()

    try:
        with check('m1-05'):
            w.add_object('Cube')
            w.add_object('Tetrahedron')
            w.scene.selected = 0
            resize = new_transform('Scale').with_param('x', Param(.6))
            rotate = new_transform('Rotate').with_param('z', Param(37.))
            first, second = w.scene.settings.shapes
            first = replace(first, transforms=(resize, rotate))
            base = replace(w.scene.settings, shapes=(first, second), drive='frequency',
                           frequency=Param(220.), music_gain=0.)
            audition = (replace(first, transforms=(resize, replace(rotate, enabled=False))),
                        replace(second, muted=True))
            w.scene.settings = base
            w.scene.mode = 'mixed'
            w.sync()
            w.toggle_objects('solo', 0)
            w.solo_transform(0)
            machine = replace(w.output_settings(), motion_time_offset=0., sample_rate=rate)
            expected = replace(machine, shapes=audition)
            original = replace(machine, shapes=base.shapes)
            blocks = capture_blocks(w.play, lambda c: len(c.blocks) >= 3)
            frame, samples, *_ = blocks[1]
            times = (frame + np.arange(len(samples))) / rate
            compare(samples, render(times, expected)[2], render(times, original)[2])

            w.scene.settings = replace(base, drive='notes', source=MIDI_SOURCE)
            w.audio.midi.port = SimpleNamespace(close=lambda: None)
            message = mido_module().Message('note_on', note=57, velocity=127)

            def live():
                w.play()
                assert w.audio.live and w.audio.running
                w.audio.midi.receive(message)

            blocks = capture_blocks(live, lambda c: sum(np.any(b[1]) for b in c.blocks) >= 3)
            audible = [b for b in blocks if np.any(b[1])][:3]

            def midi_reference(settings):
                synth = MidiSynth(rate)
                synth.set_options(settings.note_decay, settings.midi_channel)
                synth.handle(message)
                result = []
                for frame, segment, *_ in audible:
                    times = (frame + np.arange(len(segment))) / rate
                    result.append(select_signal(*synth.render(times, settings), settings, 'mixed'))
                return result[-1]

            last = audible[-1][1]
            compare(last, midi_reference(replace(expected, source=MIDI_SOURCE)),
                    midi_reference(replace(original, source=MIDI_SOURCE)))
            w.disconnect_midi()

            w.set_workspace('Composer')
            project = Project(clips=(Clip(0., 1., base),), notes=(Note(0., 1., 57),))
            w.set_project(project)
            w.commit_history(force=True)
            project = w.project
            w.scene.selected = 0
            w.toggle_objects('solo', 0)
            w.solo_transform(0)
            soloed = replace(project, clips=(replace(project.clips[0], settings=replace(base, shapes=audition)),))
            machine = replace(w.output_settings(), sample_rate=rate, motion_time_offset=0.)
            w.seek_song(0.)
            blocks = capture_blocks(lambda: w.start_song(count_in=0), lambda c: len(c.blocks) >= 4)
            w.stop_song()
            frame, samples, *_ = blocks[2]
            times = (frame + np.arange(len(samples))) / rate
            compare(samples, render_song(times, soloed, machine), render_song(times, project, machine))

            w.seek_song(.15)
            w.composer_panel.cycle.setChecked(True)
            blocks = capture_blocks(lambda: w.update_cycle(w.output_settings()), lambda c: len(c.blocks) >= 3)
            w.composer_panel.cycle.setChecked(False)
            cycle, _, reason = song_cycle(soloed, .15, machine)
            unsoloed, _, _ = song_cycle(project, .15, machine)
            assert not reason, reason
            compare(w.cycle_buffer, cycle, unsoloed)
            frame, samples, *_ = blocks[1]
            indices = (frame + np.arange(len(samples))) % len(cycle)
            compare(samples, cycle[indices], unsoloed[indices])

            warnings = []
            w.warn = lambda title, body: warnings.append((title, body))
            frames = round(float(project.seconds(project.end_beats)) * rate)
            expected_audio = render_song(np.arange(frames) / rate, soloed, machine)
            original_audio = render_song(np.arange(frames) / rate, project, machine)
            wav = Path(folder) / 'audition.wav'
            w.export(path=wav, format='WAV', rate=rate, depth=24, range='whole')
            assert wait_until(wav.exists, 10000), 'WAV export did not finish'
            w.tick()
            audio, actual_rate = soundfile.read(wav)
            assert actual_rate == rate
            compare(audio, expected_audio, original_audio)
            assert len(warnings) == 1 and warnings[0][0] == 'Solo active'
            assert 'object and transform solo' in warnings[0][1]

            target = Path(folder) / 'audition.mp4'
            ffmpeg = video_export.find_ffmpeg()
            assert ffmpeg, 'ffmpeg required for video export'
            timer = QTimer()
            file_dialogs = []

            def drive_export():
                dialog = app.activeModalWidget()
                if isinstance(dialog, video_export.VideoExportDialog):
                    dialog.resolution.addItem('192 × 192', (192, 192))
                    dialog.resolution.setCurrentIndex(dialog.resolution.count() - 1)
                    dialog.encoder.setCurrentText('Software')
                    dialog.accept()
                elif isinstance(dialog, QFileDialog):
                    file_dialogs.append(dialog.windowTitle())
                    dialog.findChild(QLineEdit, 'fileNameEdit').setText(str(target))
                    dialog.accept()
                    if len(file_dialogs) > 5 and dialog.isVisible():
                        dialog.reject()

            timer.timeout.connect(drive_export)
            timer.start(10)
            frame_source = (nullcontext() if app.platformName() == 'cocoa'
                            else patch.object(video_export, 'VideoRenderer', HeadlessFrames))
            try:
                with frame_source:
                    w.export_video()
                    assert wait_until(lambda: not w.exporting, 45000), 'video export did not finish'
            finally:
                timer.stop()
            assert target.is_file(), (errors, file_dialogs)
            assert len(warnings) == 2 and warnings[1] == warnings[0]
            decoded = subprocess.check_output([str(ffmpeg), '-v', 'error', '-i',
                                               str(target), '-vn', '-f', 'f32le', '-'])
            video_audio = np.frombuffer(decoded, dtype='<f4').reshape(-1, 2)
            assert len(video_audio) >= len(expected_audio)
            video_audio = video_audio[:len(expected_audio)]
            solo_error = np.sqrt(np.mean((video_audio - expected_audio)**2))
            full_error = np.sqrt(np.mean((video_audio - original_audio)**2))
            assert solo_error < .025 and solo_error < .25 * full_error, (solo_error, full_error)
    finally:
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
