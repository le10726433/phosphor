"""Hidden lines: native choice, kernel readiness, Undo, availability and inspection."""
import _path  # noqa: F401
import os
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from _screen import exit_cleanly_on_failure
from phosphor.editor import qt_app as q
from phosphor.engine import hidden_lines, occlusion
from phosphor.engine.model_object import MODEL_OBJECT, Model
from phosphor.engine.signal_engine import render
from phosphor.engine.transforms import new_transform

exit_cleanly_on_failure()
q.configure_graphics(); app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.resize(1000, 700); w.show(); QTest.qWait(100)
w.show_panel(q.PANEL_SCENE); w.add_object('Cube'); w.scene_sections.setCurrentIndex(0); QTest.qWait(50)
box = w.hidden_lines
change = w.hidden_change
assert w.hidden_lines_panel.isVisible() and box.isEnabled() and box.currentText() == 'Show'
assert change.isVisible() and not change.isEnabled() and change.currentText() == 'Instant'
box.setFocus(); QTest.keyClick(box, Qt.Key.Key_Down); QTest.keyClick(box, Qt.Key.Key_Return); QTest.qWait(30)
assert w.scene.shape.hidden_lines and (not occlusion.ENABLED or occlusion.status()['ready']), occlusion.status()
assert change.isEnabled() and change.currentText() == 'Instant'
w.undo(); QTest.qWait(30)
assert not w.scene.shape.hidden_lines and box.currentText() == 'Show'
w.redo(); QTest.qWait(30)
assert w.scene.shape.hidden_lines and box.currentText() == 'Hide'
assert change.isEnabled() and change.currentText() == 'Instant'
change.activated.emit(1); QTest.qWait(30)
assert w.scene.shape.hidden_change == 'Fade' and change.currentText() == 'Fade'
assert w.scene_history.undo_label == 'Hidden-line change', w.scene_history.undo_label
w.undo(); QTest.qWait(30)
assert w.scene.shape.hidden_change == 'Instant' and change.currentText() == 'Instant'
assert w.scene_history.redo_label == 'Hidden-line change', w.scene_history.redo_label
w.redo(); QTest.qWait(30)
assert w.scene.shape.hidden_change == 'Fade' and change.currentText() == 'Fade'
box.activated.emit(0); QTest.qWait(30)
assert not change.isEnabled() and change.currentText() == 'Fade'
box.activated.emit(1); QTest.qWait(30)
assert change.isEnabled() and change.currentText() == 'Fade'
w.add_object('Tilting circle'); QTest.qWait(30)
assert not w.hidden_lines_panel.isVisible()
model = Model(name='m', vertices=((0,0,0),(1,0,0)), edges=((0,1),))
w.scene.settings = replace(w.scene.settings, shapes=(replace(w.scene.shape, solid=MODEL_OBJECT, model=model),))
w.scene.selected = 0; w.sync(); QTest.qWait(30)
assert w.hidden_lines_panel.isVisible() and not w.hidden_lines_panel.isEnabled() and not box.isEnabled()
assert not change.isEnabled()
assert box.toolTip() == hidden_lines.OLD_MODEL
w.add_object('Cube')
cube = replace(w.scene.shape, hidden_lines=True, transforms=(new_transform('Fourier'),))
w.scene.settings = replace(w.scene.settings, shapes=(cube,)); w.scene.selected = 0; w.sync(); QTest.qWait(50)
assert w.hidden_lines_note.isVisible()
assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
w.edit('source', q.FREQUENCY_SOURCE)
block = render(np.arange(480)/48000, w.output_settings())[2]
assert len(block) == 480 and np.isfinite(block).all()
# The same View entry as smoke_cycle_inspector.
w.inspect_action.trigger(); QTest.qWait(150)
assert w.inspector.active and w.inspector.inspection is not None, w.inspector.error
assert w.panels[q.PANEL_INSPECT].horizontalScrollBar().maximum() == 0
print('Hidden lines: choice, kernel, Undo/Redo, availability, note, render and inspector OK', flush=True)
w.release_views(); os._exit(0)
