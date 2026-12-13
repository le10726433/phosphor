"""Audio routing, import history, linked media and export timing."""
import _path
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
_user_dir = tempfile.TemporaryDirectory()
os.environ['PHOSPHOR_USER_DIR'] = _user_dir.name

import numpy as np
from scipy.signal import correlate, correlation_lags
import soundfile
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

from _handcheck import EnvironmentSkip, PlaybackCapture, check, finish, on_primary_screen, render_match, wait, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.engine import audio_clips
from phosphor.engine import video_export as video_export_tools
from phosphor.engine.composition import COMPOSER, Note, export_song, render_song
from phosphor.engine.signal_engine import ROUTE_OFF
from phosphor.storage.project_files import read_project

RATE = 48000
# The machine's ffmpeg (Homebrew on the Mac, WinGet on Windows); '' skips the checks that need it (HF5).
FFMPEG = video_export_tools.find_ffmpeg() or ''


def application():
    q.configure_graphics()
    app = QApplication([])
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    return app


@contextmanager
def editor(app, workspace=COMPOSER, size=(1220, 840)):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace, skip_recovery=True))
    w.warn = lambda title, detail: None
    errors = []
    w.error = lambda error: errors.append(str(error))
    w.smoke_errors = errors
    w.run_dialog = lambda dialog: dialog.reject()
    w.audio.device = SimulatedDevice(RATE)
    w.signal_preferences.update(shape_redraw=False, route_mode=ROUTE_OFF, corner_dwell_us=0, switch_sweep_ms=0)
    w.composer_panel.cycle.setChecked(False)
    w.composer_panel.metronome.setChecked(False)
    w.composer_panel.timeline.roll_hear_notes = False
    on_primary_screen(w)
    w.resize(*size)
    w.show()
    wait(40)
    w.timer.stop()
    try:
        yield w
        assert not errors, errors
    finally:
        w.history_timer.stop()
        w.force_close = True
        w.shutdown_audio()
        w.release_views()
        w.close()
        app.processEvents()


def render(w, start=0., frames=RATE):
    return render_song(start + np.arange(frames) / RATE, w.output_project(),
                       replace(w.output_settings(), sample_rate=RATE))


class PaintLog:
    """Record selected drawing calls while letting Qt paint the real geometry."""
    def __init__(self, painter):
        self.painter = painter
        self.text = []
        self.outlines = []
        self.fills = []
        self.lines = []

    def __getattr__(self, name):
        return getattr(self.painter, name)

    def drawText(self, *args):
        self.text.append(args[-1])
        self.painter.drawText(*args)

    def drawRect(self, *args):
        self.outlines.append((args[0], self.painter.pen()))
        self.painter.drawRect(*args)

    def fillRect(self, *args):
        self.fills.append(args)
        self.painter.fillRect(*args)

    def drawLine(self, *args):
        self.lines.append(args)
        self.painter.drawLine(*args)


def record_paint(view, paint):
    image = QImage(view.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    painter.setFont(view.font())
    log = PaintLog(painter)
    try:
        paint(log, {key: QColor(color) for key, color in view.colors.items()})
    finally:
        painter.end()
    return log


def playback_export(w, path, *, silent=False):
    """Compare the WAV against the production device-free playback block path."""
    project = w.output_project()
    settings = replace(w.output_settings(), sample_rate=RATE)
    for clip in project.audio_clips:
        audio_clips.decoded(clip.path, clip.fingerprint, RATE)
    export_song(path, project, settings, format='WAV', depth=32, rate=RATE)
    samples, rate = soundfile.read(path, dtype='float32', always_2d=True)
    assert rate == RATE and len(samples)
    w.audio.count_in_seconds = 0.
    from phosphor.engine.track_chain import ChainState
    chain_state = ChainState()
    chunks = []
    for start in range(0, len(samples), 480):
        times = np.arange(start, min(start + 480, len(samples))) / RATE
        chunks.append(w.audio._song_block(times, settings, (project, 0.), chain_state=chain_state)[0])
    played = np.concatenate(chunks)
    assert bool(np.any(samples)) != silent
    assert render_match(samples, played)
    assert np.max(np.abs(samples - played)) <= 1e-6, 'WAV and playback disagree on the song clock'
    return samples


def match_live(w, exported, seconds):
    """Compare a timed simulated-device playback span on the exact WAV clock."""
    frames = min(round(seconds * RATE), len(exported))
    previous = w.playhead
    w.seek_song(0.)
    with PlaybackCapture(w) as capture:
        w.start_song(count_in=0)
        try:
            assert wait_until(lambda: capture.blocks and
                              capture.blocks[-1][0] + len(capture.blocks[-1][1]) >= frames,
                              round(seconds * 1000) + 3000), 'playback did not submit the requested span'
        finally:
            w.stop_song()
    w.seek_song(previous)
    position = 0
    for start, block, underflow, _ in capture.blocks:
        if position >= frames:
            break
        assert start == position and not underflow, (start, position, underflow)
        position += len(block)
    assert position >= frames
    actual = capture.samples()[:frames]
    expected = np.clip(exported[:frames], -1., 1.)
    # Playback applies a monitor-only anti-click ramp at stream startup.
    ramp = round(.005 * RATE)
    expected[:ramp] *= np.linspace(0., 1., ramp)[:len(expected), None]
    assert render_match(expected, actual)
    np.testing.assert_allclose(expected, actual, rtol=0., atol=1e-6)


def video_export(w, target=None):
    """Drive the actual video dialog and its Qt save dialog."""
    from phosphor.editor.video_export import VideoExportDialog
    if not FFMPEG: raise EnvironmentSkip('ffmpeg is not installed on this machine')
    w.preferences['ffmpeg_path'] = FFMPEG
    seen = []
    timer = QTimer(w)
    deadline = QTimer(w)
    deadline.setSingleShot(True)
    deadline.timeout.connect(lambda: QApplication.activeModalWidget() and QApplication.activeModalWidget().reject())

    def drive():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            dialog = next((widget for widget in QApplication.topLevelWidgets()
                           if isinstance(widget, (VideoExportDialog, QFileDialog)) and widget.isVisible()), None)
        if isinstance(dialog, VideoExportDialog):
            seen.append('options')
            if target is None:
                dialog.reject()
            else:
                dialog.resolution.setCurrentIndex(0)
                dialog.container.setCurrentIndex(1)
                dialog.accept()
        elif isinstance(dialog, QFileDialog):
            if 'save' not in seen:
                seen.append('save')
                dialog.setDirectory(str(target.parent))
                dialog.findChild(QLineEdit, 'fileNameEdit').setText(target.name)
            button_box = dialog.findChild(QDialogButtonBox)
            button_box.button(QDialogButtonBox.StandardButton.Save).click()
        elif dialog is not None:
            seen.append(dialog.windowTitle())
            dialog.reject()

    timer.timeout.connect(drive)
    timer.start(25)
    deadline.start(5000)
    try:
        w.export_video()
    finally:
        timer.stop()
        deadline.stop()
    assert seen == (['options'] if target is None else ['options', 'save']), seen
    if target is not None:
        assert wait_until(lambda: not w.exporting, 45000), 'video export timed out'
        assert target.is_file(), w.smoke_errors or w.status.text()


def export_done(w, target):
    w.housekeeping(display=False)
    return not w.exporting and target.exists()


def main():
    app = application()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        wav = root / 'sweep.wav'
        t = np.arange(RATE // 2) / RATE
        marker = (.25 * np.sin(2 * np.pi * (170 * t + 620 * t*t))).astype('float32')
        soundfile.write(wav, marker, RATE, subtype='FLOAT')

        with check('a1-06'), editor(app) as w:
            assert w.add_audio_clip_files([wav], 2.)
            view = w.composer_panel.timeline
            for route in ('mono', 'x', 'y'):
                menu = view.build_audio_menu(0)
                next(a for a in menu.routing.actions() if a.data() == route).trigger()
                samples = render(w, 1., len(marker))
                for axis, active in enumerate((route != 'y', route != 'x')):
                    np.testing.assert_allclose(samples[:, axis], marker if active else 0., atol=1e-7)

        with check('a1-08'), editor(app) as w:
            w.set_project(replace(w.project, bpm=123.))
            w.commit_history(force=True)
            previous = w.project
            assert w.add_audio_clip_files([wav], 2.)
            imported = w.project
            assert w.history.undo_label == 'Add audio clip'
            w.undo()
            assert w.project == previous
            w.redo()
            assert w.project == imported

        with check('a1-09'), editor(app) as w:
            assert w.add_audio_clip_files([wav], 2.)
            wav_export = root / 'export.wav'
            w.export(path=str(wav_export), format='WAV', depth=32, rate=RATE, range='whole')
            assert wait_until(lambda: export_done(w, wav_export), 10000)
            samples = soundfile.read(wav_export, always_2d=True)[0][:, 0]
            def check_alignment(signal):
                lags = correlation_lags(len(signal), len(marker), mode='full')
                values = correlate(signal, marker, method='fft')
                start = round(float(w.project.seconds(2.)) * RATE)
                assert abs(lags[values.argmax()] - start) <= RATE / 1000
                assert values.max() > .95 * np.dot(marker, marker)

            check_alignment(samples)
            assert QApplication.platformName() == 'cocoa', 'needs native for the Metal video export'
            movie = root / 'export.mkv'
            video_export(w, movie)
            data = subprocess.check_output([FFMPEG, '-v', 'error', '-i', str(movie), '-map', '0:a:0',
                                            '-ac', '2', '-ar', str(RATE), '-f', 'f32le', '-'], timeout=20)
            encoded = np.frombuffer(data, dtype='<f4').reshape(-1, 2)[:, 0]
            check_alignment(encoded)
            probe = str(Path(FFMPEG).with_name('ffprobe'))
            metadata = json.loads(subprocess.check_output(
                [probe, '-v', 'error', '-show_entries', 'stream=codec_type,start_time:format=duration',
                 '-of', 'json', str(movie)], timeout=10))
            starts = {row['codec_type']: float(row['start_time']) for row in metadata['streams']}
            assert abs(starts['audio'] - starts['video']) <= .001, starts
            assert float(metadata['format']['duration']) >= float(w.project.seconds(2.)) + len(marker)/RATE

        with check('a1-11'), editor(app) as w:
            assert w.add_audio_clip_files([wav], 2.)
            before = render(w, frames=2 * RATE)
            w.set_project(replace(w.project, bpm=60.))
            after = render(w, frames=3 * RATE)
            assert w.project.audio_clips[0].start == 2.
            assert not np.any(before[:RATE]) and not np.any(after[:2*RATE])
            np.testing.assert_array_equal(before[RATE:], after[2*RATE:])
            np.testing.assert_allclose(after[2*RATE:2*RATE+len(marker), 0], marker, atol=1e-7)

        with check('a1-10'), editor(app) as w:
            w.add_object('Cube')
            w.set_project(replace(w.project, notes=(Note(0., 4., 57),)))
            assert w.add_audio_clip_files([wav], 2.)
            expected = render(w, 1.)
            path = root / 'Song.project.json'
            w.project_path = path
            assert w.save_project()
            media = root / 'Song media'
            media.mkdir()
            moved = media / wav.name
            wav.rename(moved)
            w.open_project_path(str(path))
            assert Path(w.project.audio_clips[0].path) == moved.resolve()
            np.testing.assert_array_equal(render(w, 1.), expected)
            assert audio_clips.wait_idle(10)
            moved.unlink()
            dialogs = []
            w.run_dialog = lambda dialog: (dialogs.append(dialog.keys()), dialog.reject())
            w.open_project_path(str(path))
            assert len(dialogs) == len(dialogs[0]) == 1 and w.project.audio_clips[0].missing
            notices = []
            read_project(path, notices)
            assert f'Audio file not found: {wav.name}' in notices
            dry = render_song(1. + np.arange(RATE)/RATE, replace(w.project, audio_clips=()), w.output_settings())
            assert np.any(dry)
            np.testing.assert_array_equal(render(w, 1.), dry)
            assert w.save_project()
            assert read_project(path).audio_clips == w.project.audio_clips
    finish()


if __name__ == '__main__':
    main()
