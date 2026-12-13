"""Insert bars… / Delete bars…: dialog, ruler menu, one-step Undo and refusals."""
import _path  # noqa: F401
import os
import sys
if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QSpinBox

from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER, Project, Clip, Note
from phosphor.engine.signal_engine import Settings
from phosphor.storage import project_files


q.configure_graphics()
app = QApplication([])


def trigger(menu, text):
    next(action for action in menu.actions() if action.text() == text).trigger()
    menu.deleteLater()


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    with patch.object(project_files, 'WORKSPACE_PATH', root / 'workspace.json'), \
         patch.object(q, 'read_preferences', lambda *args: dict(q.DEFAULT_PREFERENCES)), \
         patch.object(q, 'read_signal_preferences', lambda *args: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
         patch.object(q, 'write_workspace', lambda name: project_files.write_workspace(name, root / 'workspace.json')):
        w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
        w.force_close = True
        try:
            project = Project(clips=(Clip(0., 8., Settings(), name='A'), Clip(8., 8., Settings(), name='B')),
                              notes=(Note(1., 1., 60), Note(9., 1., 64)), markers=((8., 'Verse'),))
            w.set_project(project); w.commit_history()
            wanted = {}

            def accept(dialog):
                """Drive the real BarsDialog through the window's instance hook."""
                dialog.findChild(QSpinBox, 'bars_count').setValue(wanted['count'])
                dialog.findChild(QSpinBox, 'bars_bar').setValue(wanted['bar'])
                summary = dialog.findChild(QLabel, 'bars_summary')
                if 'summary' in wanted: assert summary.text() == wanted['summary'], summary.text()
                return QDialog.DialogCode.Accepted

            w.run_dialog = accept
            # 3. Insert two bars in the middle: one Undo step, playhead at bar 3.
            wanted.update(count=2, bar=3, summary='Adds 8 beats (4.000 s) before bar 3.')
            assert w.bars_dialog('insert', 3)
            assert [clip.start for clip in w.project.clips] == [0., 16.]
            assert [note.start for note in w.project.notes] == [1., 17.]
            assert [marker[0] for marker in w.project.markers] == [16.]
            assert w.history.undo_label == 'Insert 2 bars', w.history.undo_label
            assert w.undo_action.text() == 'Undo Insert 2 bars', w.undo_action.text()
            assert abs(w.playhead - 4.0) < 1e-9, w.playhead
            w.undo(); assert w.project == project
            # 4. Insert one bar at the start from the timeline ruler menu.
            view = w.composer_panel.timeline
            wanted.update(count=1, bar=1, summary='Adds 4 beats (2.000 s) before bar 1.')
            trigger(view.build_ruler_menu(0.), 'Insert bars…')
            assert [clip.start for clip in w.project.clips] == [4., 12.]
            w.undo(); assert w.project == project
            # 5. Delete bars 3-4; deleting the whole song is refused.
            wanted.update(count=2, bar=3, summary='Removes 8 beats (4.000 s) from bar 3.')
            assert w.bars_dialog('delete', 3)
            assert [clip.start for clip in w.project.clips] == [0.]
            assert [note.start for note in w.project.notes] == [1.]
            assert w.project.markers == ()
            assert w.history.undo_label == 'Delete 2 bars', w.history.undo_label
            w.undo(); assert w.project == project
            # The selected clip is wholly inside the deleted bars: the clip after the range is selected.
            w.select_clip(1); wanted.pop('summary')
            assert w.bars_dialog('delete', 3) and w.clip_index == 0
            w.undo(); assert w.project == project
            wide = Project(clips=(Clip(0., 4., Settings(), name='A'), Clip(4., 2., Settings(), name='B'),
                                  Clip(6., 6., Settings(), name='C'), Clip(12., 4., Settings(), name='D')))
            w.set_project(wide); w.commit_history(); w.select_clip(2)
            wanted.update(count=1, bar=2)
            assert w.bars_dialog('delete', 2)
            assert [c.name for c in w.project.clips] == ['A', 'C', 'D'] and w.clip_index == 1, w.clip_index
            w.undo(); assert w.project == wide
            w.set_project(project); w.commit_history()
            label = w.history.undo_label
            wanted.update(count=4, bar=1)
            assert not w.bars_dialog('delete', 1)
            assert w.project == project
            assert w.history.undo_label == label
            # 6. The Edit menu actions and their shortcut.
            assert w.insert_bars_action.text() == 'Insert bars…'
            assert w.insert_bars_action.shortcuts()
            assert w.delete_bars_action.text() == 'Delete bars…'
            assert not w.delete_bars_action.shortcuts()
            # 7. Busy refusal: playback or recording blocks bar edits.
            w.audio.composer = (w.project, 0.)
            if not w.audio.running:
                w.audio.composer = None; w.midi_recorder = object()
            assert not w.insert_bars(1, 1)
            assert w.project == project
            w.midi_recorder = None
            w.audio.composer = None
            print('Insert bars passed: dialog, ruler menu, undo, delete, refusals.')
        finally:
            w.release_views(); w.close()
