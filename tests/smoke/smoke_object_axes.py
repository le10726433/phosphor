"""Native Axes choice, Undo, tracked triads and compact editor layout."""
import _path  # noqa: F401
import os
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from phosphor.editor import qt_app as q
from phosphor.engine.transforms import ROTATE, SPIN, TRANSLATE, OBJECT_AXES, VIEW_AXES, Param, new_transform

q.configure_graphics(); app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.resize(1000, 700); w.show(); QTest.qWait(100)
w.show_panel(q.PANEL_SCENE); w.add_object('Cube'); w.scene_sections.setCurrentIndex(1); QTest.qWait(50)
panel = w.transform_panel
assert w.scene.shape.rotation_axes == OBJECT_AXES
panel.add(ROTATE); QTest.qWait(30)
box = panel.axes_boxes[ROTATE]
assert w.scene.shape.transforms[0].axes == OBJECT_AXES and box.currentText() == 'Object'
box.setFocus(); QTest.keyClick(box, Qt.Key.Key_Down); QTest.keyClick(box, Qt.Key.Key_Return); QTest.qWait(30)
assert w.scene.shape.transforms[0].axes == VIEW_AXES
w.undo(); QTest.qWait(30)
assert w.scene.shape.transforms[0].axes == OBJECT_AXES and box.currentText() == 'Object'
for kind in (ROTATE, SPIN):
    if kind == SPIN: panel.add(kind); QTest.qWait(30)
    assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0, kind

rotate = new_transform(ROTATE, axes=OBJECT_AXES).with_param('z', Param(90.))
for offset, beside in ((2., False), (40., True)):
    translate = new_transform(TRANSLATE).with_param('x', Param(offset))
    w.scene.settings = replace(w.scene.settings, drawing_gain=.2, shapes=(replace(w.scene.shape, transforms=(translate, rotate)),))
    w.overlay(0.)
    scope = w.host.scope; width, height = scope.width(), scope.height()
    np.testing.assert_allclose(w.frame_triads['scene'][0], [65., height-65.])
    origin, axes, actual_beside = w.frame_triads['object']
    assert actual_beside == beside
    # The Object Rotate Z 90 turns the object's X axis to screen up (y is down on screen).
    np.testing.assert_allclose(axes[0], [0., -39.], atol=1e-9); np.testing.assert_allclose(axes[1], [-39., 0.], atol=1e-9)
    np.testing.assert_allclose(w.frame_triads['scene'][1][:2], [[39., 0.], [0., -39.]], atol=1e-9)
    if not beside:
        shape = w.scene.shape
        scale = .45*min(width, height)*w.scene.settings.drawing_gain
        np.testing.assert_allclose(origin, [width/2+(shape.position_x+offset*shape.shape_size)*scale,
                                            height/2-shape.position_y*scale])
print('Object axes: toggle, Undo, triads and layout OK', flush=True)
w.release_views(); os._exit(0)
