import _path
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication, QDialogButtonBox

from _handcheck import PlaybackCapture, check, finish, render_match, wait, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.editor.export_dialog import ExportDialog
from phosphor.engine.composition import Note, render_song


RATES = (44100, 48000, 88200, 96000, 176400, 192000)
LABELS = [f'{rate / 1000:g} kHz' for rate in RATES]
q.configure_graphics()
app = QApplication([])


def window(workspace='Sandbox'):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
    w.remember_recent = False
    w.error = lambda message: errors.append(str(message))
    w.audio.device = SimulatedDevice(48000, rates=(48000, 96000))
    w.resize(1000, 700)
    w.show()
    wait(80)
    return w


def close(w):
    w.timer.stop()
    w.preferences_save.stop()
    w.signal_save.stop()
    w.shutdown_audio()
    w.force_close = True
    w.release_views()
    w.close()


def play(w, status):
    w.add_object('Cube')
    w.edit('source', q.FREQUENCY_SOURCE)
    with PlaybackCapture(w) as capture:
        try:
            w.play()
            assert wait_until(lambda: status in w.status.text() and len(capture.blocks) >= 4, 4000), (
                w.status.text(), errors)
            assert np.any(capture.samples())
        finally:
            w.audio.stop()


errors = []
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / 'signal.json'
    read_preferences = q.read_signal_preferences
    patcher = patch.multiple(q, SIGNAL_PREFERENCES_PATH=path,
                             read_signal_preferences=lambda: read_preferences(path))
    patcher.start()
    w = window()
    with check('p7c-04'):
        side = w.signal_editor.findChild(q.QComboBox, 'output_rate')
        w.show_signal_preferences()
        dialog = w.signal_dialog
        rate = dialog.findChild(q.QComboBox, 'output_rate')
        buttons = dialog.findChild(QDialogButtonBox)
        for control in (side, rate):
            assert [control.itemText(i) for i in range(control.count())] == ['Follow device', *LABELS]
        rate.setCurrentText('96 kHz')
        buttons.button(QDialogButtonBox.StandardButton.Apply).click()
        dialog.reject()
        assert side.currentText() == '96 kHz'
        play(w, '96 kHz stereo XY')
        restarted = window()
        try:
            control = restarted.signal_editor.findChild(q.QComboBox, 'output_rate')
            assert control.currentText() == '96 kHz' and restarted.audio.requested_rate == 96000
            restarted.show_signal_preferences()
            dialog = restarted.signal_dialog
            buttons = dialog.findChild(QDialogButtonBox)
            buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).click()
            assert control.currentText() == 'Follow device'
            assert not restarted.audio.requested_rate
            dialog.reject()
        finally:
            close(restarted)

    with check('p7c-05'):
        w.apply_signal_preferences(dict(q.DEFAULT_SIGNAL_PREFERENCES, output_rate=192000))
        play(w, 'Output rate 192 kHz is not available on this device; playing at 48 kHz.')
    close(w)

    with check('p7c-07'):
        song = window(q.COMPOSER)
        try:
            song.add_object('Cube')
            song.store_clip_scene()
            song.set_project(replace(song.project, notes=(Note(0., 2., 57),)))
            project = song.output_project()
            duration = float(project.seconds(project.end_beats))
            dialog = ExportDialog(song, song.preferences, duration)
            assert [dialog.rate.itemData(i) for i in range(dialog.rate.count())] == list(RATES)
            assert [dialog.rate.itemText(i) for i in range(dialog.rate.count())] == LABELS
            dialog.format.setCurrentText('WAV')
            dialog.depth.setCurrentIndex(dialog.depth.findData(32))
            dialog.rate.setCurrentIndex(dialog.rate.findData(192000))
            format, depth, rate, span = dialog.choices()
            target = Path(folder) / 'song.wav'
            song.export(path=target, format=format, depth=depth, rate=rate, range=span)
            assert wait_until(target.exists, 20000), errors
            actual, actual_rate = sf.read(target, dtype='float32', always_2d=True)
            expected = render_song(np.arange(round(duration * rate)) / rate, project,
                                   replace(song.output_settings(), sample_rate=rate, motion_time_offset=0.))
            assert actual_rate == 192000 and actual.shape == expected.shape
            assert np.any(actual) and render_match(actual, expected)
        finally:
            close(song)
    patcher.stop()

finish()
