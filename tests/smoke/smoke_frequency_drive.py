"""FQ1: Frequency drive, Time varying and its Composer lane. Native or --headless."""
import _path  # noqa: F401
import os
import sys
if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER, SANDBOX, Clip, Note, Project, render_song
from phosphor.engine.lane_access import blocks, get_points, set_points
from phosphor.engine.signal_engine import Settings, render, source_frequency

q.configure_graphics()
surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=SANDBOX))
w.remember_workspace = w.remember_recent = False


def choose_drive(text):
    index = w.drive_box.findText(text)
    assert index >= 0
    w.drive_box.setCurrentIndex(index); w.drive_box.activated.emit(index)


try:
    w.apply_preferences(q.DEFAULT_PREFERENCES)
    w.apply_signal_preferences(q.DEFAULT_SIGNAL_PREFERENCES)
    w.resize(1220, 840); w.show(); app.processEvents(); w.timer.stop()
    w.add_object('Cube'); w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(0)
    w.commit_scene_history(force=True)
    h = w.scene_history; size = h._index
    w.edit('source', q.FREQUENCY_SOURCE); w.commit_scene_history(force=True)
    assert h._index == size + 1 and h.undo_label == 'Change source'
    assert w.scene.settings.drive == 'frequency' and w.tone_panel.isVisible()
    assert not w.scale_panel.isVisible() and not w.tempo_panel.isVisible() and not w.drive_box.isVisible()
    w.undo(); assert w.scene.settings.drive == 'notes'
    w.redo(); assert w.scene.settings.drive == 'frequency'

    before = w.scene.settings.frequency; size = h._index
    w.edit('frequency', 330.); w.commit_scene_history(force=True)
    assert w.scene.settings.frequency.value == 330. and h._index == size + 1
    w.undo(); assert w.scene.settings.frequency == before
    w.redo(); assert w.scene.settings.frequency.value == 330.

    param = w.scene.settings.frequency
    w.frequency_field.changed.emit(replace(param, expression='110*2**(p/4)'))
    w.commit_scene_history(force=True)
    assert w.scene.settings.frequency.expression == '110*2**(p/4)'
    settings = w.output_settings()
    times = np.arange(128) / settings.sample_rate
    for offset in (0., 4.):
        assert np.isfinite(render(times + offset, settings)[2]).all()
    rates = source_frequency(np.array([0., 4.]), settings)
    assert rates[1] > rates[0] > 0., rates
    before = w.scene.settings
    w.frequency_field.changed.emit(replace(before.frequency, expression='110+s'))
    assert w.scene.settings is before
    assert w.frequency_error.isVisible() and w.frequency_error.text()
    assert not w.frequency_field.automation_allowed
    sandbox_frequency = before.frequency

    # A fresh Composer project: the Drive row shares the panel with Frequency.
    w.set_workspace(COMPOSER)
    w.set_project(Project(notes=(Note(0., 8., 57),), clips=(Clip(0., 8., Settings()),)))
    w.select_clip(0); w.add_object('Cube'); w.commit_history()
    w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(0); app.processEvents()
    assert w.drive_box.isVisible() and w.drive_box.currentText() == 'Notes'
    assert not w.frequency_field.isVisible()
    notes_project = w.project
    choose_drive('Frequency'); w.commit_history()
    frequency_project = w.project
    assert w.undo_action.text() == 'Undo Change drive', w.undo_action.text()
    assert w.project.clips[0].settings.drive == 'frequency'
    assert w.frequency_field.isVisible() and w.frequency_field.automation_allowed
    w.undo(); assert w.project == notes_project and w.project.clips[0].settings.drive == 'notes'
    w.redo(); assert w.project == frequency_project and w.project.clips[0].settings.drive == 'frequency'

    key = ('scene_frequency', 'value')
    w.automate(key, True); w.commit_history()
    clip = w.project.clips[0]; points = get_points(clip, key)
    assert len(points) >= 2 and clip.settings.frequency.points == points
    assert any(block.title == 'Scene › Frequency' for block in blocks(clip))
    changed = list(points); changed[1] = (points[1][0], .5, *points[1][2:])
    alternate = replace(w.project, clips=(set_points(clip, key, tuple(changed)),))
    times = np.linspace(0., float(w.project.seconds(clip.end)), 4096, endpoint=False)
    machine = replace(w.output_settings(), drive='notes', source=q.SCALE_NAME)
    samples = render_song(times, w.project, machine)
    other = render_song(times, alternate, machine)
    assert np.isfinite(samples).all() and np.isfinite(other).all()
    assert not np.allclose(samples, other)

    # Split inside the lane (user decision 4): the right clip stores a frequency anchor; Undo and Redo restore it.
    w.set_project(alternate); w.commit_history()
    view = w.composer_panel.timeline
    view.set_playhead(3.137); view.split_at_playhead(); app.processEvents(); w.commit_history()
    assert len(w.project.clips) == 2, w.project.clips
    anchor = w.project.clips[1].settings.frequency_anchor
    assert anchor is not None and 0 <= anchor[1] < 1, anchor
    split_project = w.project
    w.undo(); assert len(w.project.clips) == 1 and w.project.clips[0].settings.frequency_anchor is None
    w.redo(); assert w.project.clips[1].settings.frequency_anchor == anchor
    np.testing.assert_allclose(render_song(times, w.project, machine), render_song(times, alternate, machine), atol=1e-9, rtol=0)
    w.undo(); w.select_clip(0); app.processEvents()
    assert len(w.project.clips) == 1

    w.frequency_field.changed.emit(replace(w.frequency_field.param, expression='220+20*sin(tau*t)'))
    w.commit_history()
    assert w.project.clips[0].settings.frequency.expression == '220+20*sin(tau*t)'

    # Clicking a note under a Frequency clip sounds the note: the audition buffer equals the one the same
    # clip gives at Notes drive. audio.start is replaced by a recorder (no device needed); set_cycle runs as usual.
    w.composer_panel.cycle.setChecked(False); w.audio.stop()
    starts = []; native_start = w.audio.start
    w.audio.start = lambda *args, **kwargs: starts.append((args, kwargs))
    try:
        def audition_buffer():
            starts.clear(); w.note_audition = None
            note = w.project.notes[0]
            w.audition_note(note.pitch, note.start)
            assert starts, 'the audition must reach audio.start'
            (machine, _), kwargs = starts[-1]
            return kwargs['cycle_factory'](machine)
        under_frequency = audition_buffer()
        frequency_clip_project = w.project
        w.set_project(replace(w.project, clips=tuple(replace(c, settings=replace(c.settings, drive='notes'))
                                                     for c in w.project.clips)))
        under_notes = audition_buffer()
        assert float(np.abs(under_notes).max()) > 1e-3, 'the audition is silent'
        assert np.array_equal(under_frequency, under_notes), 'a note under a Frequency clip must sound the note'
        w.set_project(frequency_clip_project)
    finally:
        w.audio.stop(); w.audio.start = native_start
        w.audio.set_cycle(None); w.note_audition = None

    w.set_workspace(SANDBOX)
    assert w.scene.settings.drive == 'frequency' and w.scene.settings.frequency == sandbox_frequency
    assert sandbox_frequency.value == 330. and sandbox_frequency.expression
    w.send_to_composer()
    sent = w.project.clips[w.clip_index]
    assert sent.settings.drive == 'notes' and sent.settings.frequency == sandbox_frequency
    assert 'set to Notes drive' in w.statusBar().currentMessage()
finally:
    w.history_timer.stop(); w.timer.stop(); w.force_close = True
    w.shutdown_audio(); w.release_views(); w.close()

print('smoke_frequency_drive: ok', flush=True)
