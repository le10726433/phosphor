"""Hand checks for wave 30 (FQ1, Frequency drive) not asserted by smoke_frequency_drive.

fq1-02 the Sandbox field's place and refusals, the expression's octave per four beats and a click-free glide;
fq1-03 a Frequency clip plays its own pitch and dims the notes inside it only; fq1-05 a dropped scene file;
fq1-06 cycle audition in a Frequency clip.
"""
import _path  # noqa: F401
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
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication

from _handcheck import check, click_report, finish, on_primary_screen, wait
from phosphor.audio.audio_preview import select_signal
from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER, SANDBOX, FREQUENCY_TOO_LOW, Clip, Note, Project, render_song
from phosphor.engine.signal_engine import Settings, Shape, render, source_frequency
from phosphor.engine.transforms import Param

RATE = 48000
q.configure_graphics()
app = QApplication([])


def periodic(samples, period):
    """Largest change over one period against the signal's own range (0 = exactly periodic)."""
    x = np.asarray(samples, dtype=np.float64)
    span = float(np.ptp(x)) or 1.
    return float(np.max(np.abs(x[period:] - x[:-period]))) / span


def bottom_of_visible(widget, root):
    return widget.mapTo(root, QPoint(0, widget.height())).y()


with tempfile.TemporaryDirectory() as folder, \
        patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), \
        patch.object(q.Window, 'remember_file', lambda *args: None):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=SANDBOX))
    w.remember_workspace = w.remember_recent = False
    try:
        on_primary_screen(w)
        w.resize(1000, 700); w.show(); wait(150); w.timer.stop()

        with check('fq1-02'):
            w.add_object('Cube'); w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(0)
            w.commit_scene_history(force=True)
            w.edit('source', q.FREQUENCY_SOURCE); w.commit_scene_history(force=True); wait(50)
            assert w.scene.settings.drive == 'frequency'
            assert w.tone_panel.isVisible() and w.frequency_field.isVisible() and w.frequency_caption.isVisible()
            assert not w.scale_panel.isVisible() and not w.tempo_panel.isVisible() and not w.midi_file_row.isVisible()
            # The field sits at the foot of the Scene tab: nothing visible in its column is drawn below it.
            column = w.tone_panel.parentWidget()
            foot = bottom_of_visible(w.tone_panel, column)
            below = [child.objectName() or type(child).__name__ for child in column.findChildren(type(w.tone_panel))
                     if child.isVisible() and child.parentWidget() is column and child is not w.tone_panel
                     and child.mapTo(column, QPoint(0, 0)).y() >= foot]
            assert not below, ('drawn below the Frequency field', below)
            # Time varying 110*2**(p/4): an octave every four beats, gliding between.
            w.frequency_field.changed.emit(replace(w.frequency_field.param, expression='110*2**(p/4)'))
            w.commit_scene_history(force=True)
            settings = w.output_settings()
            beat = 60 / settings.bpm
            rates = source_frequency(np.array([0., 2*beat, 4*beat, 8*beat]), settings)
            assert np.allclose(rates, [110., 110*2**.5, 220., 440.], rtol=1e-6), rates
            # x is refused inline like s; the scene keeps its expression.
            before = w.scene.settings
            w.frequency_field.changed.emit(replace(before.frequency, expression='110+x'))
            assert w.scene.settings is before and w.frequency_error.isVisible() and w.frequency_error.text()
            w.frequency_field.changed.emit(replace(before.frequency, expression='110*2**(p/4)'))
            # The glide is click-free: no sample step stands out at the beat lines or between them.
            seconds = 8 * beat
            times = np.arange(int(seconds * RATE) + RATE // 2) / RATE
            machine = replace(w.output_settings(), sample_rate=RATE)
            samples = select_signal(*render(times, machine), machine, w.scene.mode)
            assert np.isfinite(samples).all()
            # No pitch steps: the frequency moves by a tiny fraction of a semitone from sample to sample.
            pitch = np.log2(source_frequency(times, machine))
            assert np.all(np.diff(pitch) >= 0) and np.max(np.diff(pitch)) < 1e-4, np.max(np.diff(pitch))
            frames = [round(k * beat / 2 * RATE) for k in range(1, 16)]
            worst = max(row['ratio'] for row in click_report(samples, RATE, frames))
            assert worst <= 1, ('a step in the glide', worst)
            # Undo and Redo step through the expression edit.
            w.undo(); assert not w.scene.settings.frequency.expression
            w.redo(); assert w.scene.settings.frequency.expression == '110*2**(p/4)'
            # The tab fits 1000 x 700 at this scale with no sideways scroll.
            assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
            print(f'fq1-02 glide worst step ratio {worst:.3f}', flush=True)

        with check('fq1-03'):
            w.set_workspace(COMPOSER)
            notes = (Note(0., 4., 57), Note(4., 4., 57), Note(8., 4., 57))
            w.set_project(Project(bpm=120., notes=notes, clips=(Clip(4., 4., Settings(shapes=(Shape(),))),)))
            w.select_clip(0); w.commit_history(); wait(30)
            index = w.drive_box.findText('Frequency')
            w.drive_box.setCurrentIndex(index); w.drive_box.activated.emit(index); w.commit_history()
            w.edit('frequency', 320.); w.commit_history()
            clip = w.project.clips[0]
            assert clip.settings.drive == 'frequency' and clip.settings.frequency.value == 320.
            machine = replace(w.output_settings(), sample_rate=RATE)
            start = float(w.project.seconds(clip.start)) + .25
            times = start + np.arange(RATE // 2) / RATE
            song = render_song(times, w.project, machine)
            # 48 kHz / 320 Hz = 150 samples: the clip repeats every 150 samples (its pitch), not every 218 (A3).
            assert periodic(song[:, 0], 150) < 1e-3 and periodic(song[:, 0], 75) > .05, \
                (periodic(song[:, 0], 150), periodic(song[:, 0], 75))
            # The notes dim only inside the clip: the overlay rects stop at the clip's edges.
            view = w.composer_panel.timeline
            view.scale, view.scroll = 30., 0.
            fills = []

            class Painter:
                def fillRect(self, rect, colour): fills.append((rect.left(), rect.right()))

            visible = list(enumerate(w.project.notes))
            view.dim_frequency_notes(Painter(), dict(background='#000000'), visible)
            assert fills and all(view.x_of(4.) - .5 <= left and right <= view.x_of(8.) + .5 for left, right in fills), fills
            assert view.frequency_at(5.) and not view.frequency_at(1.) and not view.frequency_at(9.)

        with check('fq1-05'):
            w.set_workspace(SANDBOX)
            w.edit('frequency', 300.); w.frequency_field.changed.emit(Param(300.)); w.commit_scene_history(force=True)
            assert w.scene.settings.drive == 'frequency' and w.scene.settings.frequency.value == 300.
            path = root / 'Frequency drop.scene.json'
            w.sandbox_scene.save(path)
            w.set_workspace(COMPOSER)
            view = w.composer_panel.timeline
            before = w.project.clips
            beat = before[-1].end + 1.
            view.scroll = max(0., beat - 3.)
            point = QPointF(view.x_of(beat), view.metrics.ruler_height + 6)
            from phosphor.editor.browser_panel import library_mime
            data = library_mime('scenes', str(path))  # What the Library's Scenes page drags.
            event = QDropEvent(point, Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            view.dropEvent(event); wait(60)
            assert len(w.project.clips) == len(before) + 1, w.project.clips
            dropped = w.project.clips[-1]
            assert dropped.settings.drive == 'notes' and dropped.settings.frequency.value == 300., dropped.settings
            assert 'Notes drive' in w.statusBar().currentMessage(), w.statusBar().currentMessage()
            w.select_clip(len(w.project.clips) - 1); wait(30)
            index = w.drive_box.findText('Frequency')
            w.drive_box.setCurrentIndex(index); w.drive_box.activated.emit(index); w.commit_history()
            dropped = w.project.clips[-1]
            assert dropped.settings.drive == 'frequency' and dropped.settings.frequency.value == 300.
            machine = replace(w.output_settings(), sample_rate=RATE)
            times = float(w.project.seconds(dropped.start)) + .25 + np.arange(RATE // 2) / RATE
            song = render_song(times, w.project, machine)
            assert periodic(song[:, 0], 160) < 1e-3, periodic(song[:, 0], 160)  # 48 kHz / 300 Hz.

        with check('fq1-06'):
            w.composer_panel.cycle.setChecked(True)
            starts = []; native_start = w.audio.start
            w.audio.start = lambda *args, **kwargs: starts.append((args, kwargs))
            try:
                clip = w.project.clips[-1]
                w.seek_song(float(w.project.seconds(clip.start + 1.)))
                w.update_cycle(w.output_settings()); wait(30)
                buffer = w.cycle_buffer
                assert buffer is not None and len(buffer), 'no cycle in a Frequency clip'
                period = len(buffer) / w.output_settings().sample_rate
                assert abs(period * 300. - 1.) < .01, period
                w.edit('frequency', 2.); w.commit_history()
                assert w.project.clips[-1].settings.frequency.value == 2.
                w.cycle_key = None
                w.update_cycle(w.output_settings()); wait(30)
                assert w.cycle_buffer is None and w.cycle_reason == FREQUENCY_TOO_LOW, (w.cycle_reason,)
                assert 'below 5 Hz' in w.statusBar().currentMessage(), w.statusBar().currentMessage()
            finally:
                w.audio.start = native_start; w.audio.set_cycle(None); w.composer_panel.cycle.setChecked(False)
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
