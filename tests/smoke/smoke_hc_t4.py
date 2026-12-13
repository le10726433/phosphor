"""Map formulas, controls, and Composer persistence."""
import _path
from smoke_hc_a1 import application, editor, q
from _handcheck import check, finish, wait
from pathlib import Path
import tempfile

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea, QStyle, QStyleOptionComboBox
from phosphor.engine.composition import SANDBOX
from phosphor.engine.signal_engine import posed_object
from phosphor.engine.transforms import MAP

RIPPLE = 'x + 0.2*sin(3*y + tau*t)'


def prepare(w):
    w.add_object('Text')
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(1)
    panel = w.transform_panel
    base = w.scene.shape
    assert base is not None
    panel.add(MAP)
    wait(25)
    return base, panel, panel.editors[MAP][1]


def enter(field, formula):
    field.expression.setFocus()
    field.expression.setText(formula)
    QTest.keyClick(field.expression, Qt.Key.Key_Return)


app = application()
with check('t4-01'), editor(app, SANDBOX, (1000, 700)) as w:
    base, panel, fields = prepare(w)
    assert (w.width(), w.height()) == (1000, 700)
    assert [field.caption.text() for field in fields] == ['X′', 'Y′', 'Z′']
    assert [field.expression.text() for field in fields] == ['x', 'y', 'z']
    np.testing.assert_array_equal(posed_object(0., base)[0], posed_object(0., w.scene.shape)[0])
    combo = panel.map_presets
    assert combo.isVisible() and combo.currentText() == 'Load an example…'
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    text_rect = combo.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                              QStyle.SubControl.SC_ComboBoxEditField, combo)
    assert text_rect.width() >= combo.fontMetrics().horizontalAdvance(combo.currentText())
    for field in fields:
        assert field.isVisible() and field.caption.isVisible() and field.expression.isVisible()
        assert field.rect().contains(field.expression.geometry())
        assert field.caption.fontMetrics().horizontalAdvance(field.caption.text()) <= field.caption.contentsRect().width()
        assert field.expression.fontMetrics().horizontalAdvance(field.expression.text()) < field.expression.contentsRect().width()
    ancestor = panel.parentWidget()
    while ancestor is not None:
        if isinstance(ancestor, QScrollArea):
            assert ancestor.horizontalScrollBar().maximum() == 0
            assert panel.width() <= ancestor.viewport().width()
        ancestor = ancestor.parentWidget()

with check('t4-02'), editor(app, SANDBOX) as w:
    base, panel, fields = prepare(w)
    enter(fields[0], RIPPLE)
    shape = w.scene.shape
    for seconds in (0., .25, .5):
        original = posed_object(seconds, base)[0]
        rendered = posed_object(seconds, shape)[0]
        np.testing.assert_allclose(rendered[:, 1], original[:, 1], atol=1e-12)
        assert np.max(np.abs(rendered[:, 0] - original[:, 0])) > .01
        np.testing.assert_allclose(rendered, posed_object(seconds + 1., shape)[0], atol=1e-12)
    assert not np.allclose(posed_object(0., shape)[0], posed_object(.25, shape)[0])
    assert 'ƒ' in panel.list.item(0).text()
    enter(fields[0], '')
    assert fields[0].expression.text() == 'x'
    np.testing.assert_array_equal(posed_object(.25, w.scene.shape)[0], posed_object(.25, base)[0])

with check('t4-03'), editor(app, SANDBOX) as w:
    _, panel, fields = prepare(w)
    enter(fields[0], RIPPLE)
    before = posed_object(.25, w.scene.shape)[0].copy()
    enter(fields[0], 'x +')
    assert panel.error.isVisible() and panel.error.text()
    assert w.scene.shape.transforms[0].params[0].expression == RIPPLE
    np.testing.assert_array_equal(posed_object(.25, w.scene.shape)[0], before)

with check('t4-06'), editor(app) as w, tempfile.TemporaryDirectory() as folder:
    _, panel, fields = prepare(w)
    enter(fields[0], RIPPLE)
    w.commit_history(now=100., force=True)
    old = w.scene.shape.transforms
    panel.map_presets.setCurrentIndex(1)
    panel.map_presets.activated.emit(1)
    w.commit_history(now=101., force=True)
    assert w.scene.shape.transforms != old
    w.composer_panel.timeline.setFocus()
    wait(10)
    w.undo()
    assert w.scene.shape.transforms == old
    w.project_path = Path(folder) / 'Map.project.json'
    assert w.save_project()
    w.open_project_path(str(w.project_path))
    assert w.scene.shape.transforms == old
    menu = panel.build_step_menu(0)
    assert any(a.text() == 'Automate On/Off' and a.isEnabled() for a in menu.actions())
    assert all(field.auto_button is None and field.fx_button is None
               and field.expression.contextMenuPolicy() != Qt.ContextMenuPolicy.CustomContextMenu
               for field in fields)
finish()
