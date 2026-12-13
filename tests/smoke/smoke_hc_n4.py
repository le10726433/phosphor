import _path
import os
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication
from _handcheck import bring_to_front, check, finish, key
from phosphor.editor import qt_app as q
from phosphor.editor.composer_view import NOTE_ROLL
from phosphor.engine.composition import Note

q.configure_graphics()
app = QApplication([])

with patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
    try:
        w.show()
        w.timer.stop()
        view = w.composer_panel.timeline
        view.set_roll(NOTE_ROLL)
        view.roll_hear_notes = False
        view.snap = .25

        def select(notes):
            w.set_project(replace(w.project, notes=notes))
            w.commit_history(force=True)
            view.focus_kind = 'notes'
            view.note_selection = set(range(len(notes)))
            view.setFocus()

        with check('n4-01'):
            assert app.platformName() == 'cocoa', 'needs native'
            bring_to_front(w)
            original = (Note(1., 1., 60), Note(2., 1., 64))
            for snap, pitches in [(False, (61, 65)), (True, (62, 65))]:
                select(original)
                view.roll_scale, view.roll_scale_root, view.roll_scale_snap = 'Major', 0, snap
                key('up')
                assert w.project.notes == tuple(replace(n, pitch=p) for n, p in zip(original, pitches))
                key('down')
                assert w.project.notes == original

        with check('n4-10'):
            chord = tuple(Note(1., 2., p) for p in (60, 64, 67))
            for direction, offsets in [('up', (0, .125, .25)), ('down', (.25, .125, 0))]:
                select(chord)
                view.strum_selection(.125, direction)
                assert tuple(n.start for n in sorted(w.project.notes, key=lambda n: n.pitch)) == tuple(
                    1 + offset for offset in offsets)
                assert all(n.end == 3. for n in w.project.notes)
            for pattern, pitches in [('up', (60, 64, 67)), ('down', (67, 64, 60)),
                                     ('up-down', (60, 64, 67, 64))]:
                select(chord)
                view.arpeggiate_selection(pattern)
                assert tuple((n.start, n.length, n.pitch) for n in w.project.notes) == tuple(
                    (1 + i * .25, .25, pitches[i % len(pitches)]) for i in range(8))
    finally:
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
