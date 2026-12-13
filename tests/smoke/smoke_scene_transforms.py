"""Native scene stack tabs, undo, clip lanes, Quick Add and scene frame triad.

"""
import _path  # noqa: F401
import os
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from phosphor.editor import qt_app as q
from phosphor.editor.quick_add import collect_entries
from phosphor.engine.transforms import ROTATE, OBJECT_AXES, SCENE_EXCLUDED, Param, new_transform
from phosphor.engine.lane_access import blocks, get_points

q.configure_graphics(); app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.resize(1000, 700); w.show(); QTest.qWait(100)
w.show_panel(q.PANEL_SCENE)
assert w.scene.shape is None
assert [w.scene_sections.tabText(i) for i in (1, 2)] == ['Object transform', 'Scene transform']
assert w.scene_sections.isTabEnabled(2)
w.scene_sections.setCurrentIndex(2); QTest.qWait(30)
panel = w.scene_transform_panel
assert panel.objectName() == 'scene_transform_panel'
assert not panel.add_variable_button.isVisible() and not panel.bypass_button.isVisible()
assert not panel.recipes_menu.menuAction().isVisible() and not panel.saved_menu.menuAction().isVisible()
for action in panel.kind_actions:
    if action.text() in SCENE_EXCLUDED:
        assert not action.isEnabled() and action.toolTip() == 'Object transforms only'
next(a for a in panel.kind_actions if a.text() == ROTATE).trigger(); QTest.qWait(30)
assert w.scene.settings.scene_stack[0].axes == OBJECT_AXES
assert 'scene transform' in w.undo_action.text().lower()
w.undo(); QTest.qWait(30); assert not w.scene.settings.scene_stack
w.redo(); QTest.qWait(30); assert len(w.scene.settings.scene_stack) == 1
assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0

# Quick Add remains available with an empty scene and no selected object.
w.undo(); QTest.qWait(30)
entry = next(e for e in collect_entries() if e.action == 'scene_transform' and e.payload == ROTATE)
assert not entry.needs_object and w.apply_quick_add_entry(entry)
assert w.scene_sections.currentIndex() == 2 and len(w.scene.settings.scene_stack) == 1
w.add_object('Cube')
rotate = new_transform(ROTATE, axes=OBJECT_AXES).with_param('z', Param(90.))
w.scene_transforms_changed((rotate,)); w.overlay(0.)
np.testing.assert_allclose(w.frame_triads['scene'][1][:2], [[0., -39.], [-39., 0.]], atol=1e-9)
w.release_views(); w.hide()

c = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
c.resize(1000, 700); c.show(); QTest.qWait(100)
c.show_panel(q.PANEL_SCENE); c.add_object('Cube'); c.scene_sections.setCurrentIndex(2)
# Composer merges edits on one focused control within 0.4 s (History.push): wait past that, as a person would.
c.scene_transform_panel.add(ROTATE); QTest.qWait(450)
c.automate(('shape', c.scene.selected, 'position_x'), True); QTest.qWait(450)
c.scene_transform_panel.automate.emit(0, 'y', True); QTest.qWait(30)
key = ('scene_transform', 0, 'y')
clip = c.project.clips[c.clip_index]
assert get_points(clip, key)
visible_blocks = blocks(clip)
assert visible_blocks[0].title == 'Scene › 1. Rotate'
assert visible_blocks[1].key[0] == 'shape'
assert c.composer_panel.timeline.isVisible()
# The roll's "+ ◆" picker has its own Scene submenu, never one keyed as an object (Gemini review).
picker = c.composer_panel.timeline.build_automate_menu(clip)
titles = [action.text() for action in picker.actions() if action.menu() is not None]
assert titles[:2] == ['Beam', 'Scene'], titles  # AN3: the project Beam submenu comes first.
scene_menu = next(action.menu() for action in picker.actions() if action.text() == 'Scene')
scene_items = [action.data() for action in scene_menu.actions()]
assert key in scene_items and all(k[0] == 'scene_transform' for k in scene_items)
assert c.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
c.undo(); QTest.qWait(30)
assert len(c.scene.settings.scene_stack) == 1 and not get_points(c.project.clips[c.clip_index], key)
print('Scene transforms: tabs, Add, Undo/Redo, lanes, Quick Add, triad and layout OK', flush=True)
c.release_views(); os._exit(0)
