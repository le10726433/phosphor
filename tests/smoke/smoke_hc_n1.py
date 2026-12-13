import _path
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialog
from _handcheck import PlaybackCapture, check, finish, wait, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.engine.composition import Note, new_project
from phosphor.engine.midi_notes import write_midi
from phosphor.storage.project_files import project_document

q.configure_graphics()
app = QApplication([])
rate = 48000
pitches = (60, 64, 67)

with TemporaryDirectory() as folder, \
     patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
    w.audio.device = SimulatedDevice(rate)
    w.audio.requested_rate = rate
    w.ask = lambda *args: True
    errors = []
    w.error = lambda error: errors.append(str(error))
    w.show()
    w.timer.stop()
    w.add_object('Cube')
    w.commit_history(force=True)
    baseline = w.project

    def verify_take(chords):
        assert app.platformName() == 'cocoa', 'needs native'
        probe = subprocess.run([sys.executable, '-c', 'import rtmidi; rtmidi.MidiIn()'],
                               capture_output=True, text=True, timeout=8)
        assert probe.returncode == 0, f'CoreMIDI input is unavailable: {probe.stderr.strip()}'
        import rtmidi

        name = 'Phosphor handcheck ' + uuid4().hex
        port = rtmidi.MidiOut()
        port.open_virtual_port(name)
        child = None

        def matching_port():
            return next((listed for listed in w.audio.midi.names() if name in listed), None)

        try:
            if not wait_until(matching_port, 800):
                port.close_port()
                script = (
                    'import ast, rtmidi, sys\n'
                    'p = rtmidi.MidiOut(); p.open_virtual_port(sys.argv[1])\n'
                    'for line in sys.stdin:\n'
                    '    p.send_message(ast.literal_eval(line))\n'
                )
                child = subprocess.Popen([sys.executable, '-c', script, name],
                                         stdin=subprocess.PIPE, text=True)

                def send(data):
                    child.stdin.write(repr(data) + '\n')
                    child.stdin.flush()
            else:
                send = port.send_message
            assert wait_until(matching_port, 4000), 'virtual MIDI source not listed'
            selected = matching_port()
            w.refresh_ports()

            def listed_in_editor():
                w.housekeeping(display=False)
                return w.devices.findData(selected) >= 0

            assert wait_until(listed_in_editor, 4000), 'virtual MIDI source not listed in the editor'
            w.rebuild_record_midi_menu()
            menu = w.composer_panel.record_midi_menu
            next(a for a in menu.actions() if a.text() == selected).trigger()
            assert w.audio.midi.port_name == selected and w.audio.midi.port is not None, errors
            w.set_project(replace(baseline, chords=chords))
            w.commit_history(force=True)
            w.seek_song(0.)
            panel = w.composer_panel
            panel.count_in.setCurrentIndex(0)
            panel.record_overdub.setChecked(True)
            panel.record_quantise.setChecked(False)
            panel.record.setChecked(True)
            assert w.midi_recorder is not None, errors
            assert wait_until(lambda: w.audio.playback.origin is not None, 4000)

            def deliver(data):
                assert w.note_events.empty()
                send(data)
                assert wait_until(lambda: not w.note_events.empty(), 1500), f'MIDI was not delivered: {data}'
                w.drain_note_recording()

            for pitch in pitches:
                deliver([0x90, pitch, 100])
                wait(110)
            wait(450)
            for pitch in pitches:
                deliver([0x80, pitch, 0])
            panel.record.setChecked(False)
            take = w.project.notes
            assert tuple(n.pitch for n in take) == pitches, take
            if chords:
                assert min(n.end for n in take) - take[-1].start > .65
            else:
                assert all(abs(a.end - b.start) < 1e-7 for a, b in zip(take, take[1:])), take

            start = round(float(w.project.seconds(take[-1].start)) * rate) + 4000
            count = 12000
            w.seek_song(0.)
            with PlaybackCapture(w) as capture:
                w.start_song(count_in=0)
                assert wait_until(lambda: sum(len(block[1]) for block in capture.blocks) >= start + count, 4000)
                w.stop_song()
                samples = capture.samples()[start:start + count]
            assert np.max(np.abs(samples)) > .01
            times = np.arange(count) / rate
            window = np.hanning(count)[:, None]
            amplitudes = []
            for pitch in pitches:
                hz = 440 * 2 ** ((pitch - 69) / 12)
                amplitudes.append(np.linalg.norm(np.sum(
                    samples * window * np.exp(-2j * np.pi * hz * times)[:, None], axis=0)))
            assert amplitudes[-1] > 1., amplitudes
            if chords:
                assert min(amplitudes) > .15 * max(amplitudes), amplitudes
            else:
                assert max(amplitudes[:2]) < .05 * amplitudes[-1], amplitudes
        finally:
            w.stop_song()
            w.disconnect_midi()
            if child is not None:
                child.stdin.close()
                child.wait(timeout=5)
            else:
                port.close_port()

    try:
        with check('n1-01'):
            verify_take(True)
        with check('n1-02'):
            verify_take(False)
        with check('n1-05'):
            score = root / 'chord.mid'
            notes = tuple(Note(0., 1., pitch, 1.) for pitch in pitches) + (Note(1., 1., 65, 1.),)
            write_midi(score, replace(baseline, notes=notes, chords=True))
            for index, expected in [(0, notes), (1, (notes[2], notes[3]))]:
                options = []
                timer = QTimer()

                def supply_selection():
                    dialog = app.activeModalWidget()
                    if not isinstance(dialog, QDialog):
                        return
                    for combo in dialog.findChildren(QComboBox):
                        if combo.itemText(0) == 'All notes (chords)':
                            options.extend(combo.itemText(i) for i in range(combo.count()))
                            combo.setCurrentIndex(index)
                    dialog.accept()

                timer.timeout.connect(supply_selection)
                timer.start(10)
                try:
                    assert w.import_midi_notes(score)
                finally:
                    timer.stop()
                assert options == ['All notes (chords)', 'Melody only']
                assert w.project.notes == expected, w.project.notes

        with check('n1-06'):
            document = project_document(new_project())
            document['version'] = 3
            for field in ('chords', 'velocity', 'audio_tracks'):
                document.pop(field, None)
            old = root / 'old.project.json'
            old.write_text(json.dumps(document))
            w.confirm_project = lambda *args: True
            w.open_project_path(old)
            assert w.project_path == old
            assert not w.project.chords and not w.chords_action.isChecked()
            w.new_project()
            assert w.project_path is None
            assert w.project.chords and w.chords_action.isChecked()
    finally:
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
