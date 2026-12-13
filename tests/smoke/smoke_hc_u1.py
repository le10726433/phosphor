import _path
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from _handcheck import bring_to_front, check, drag, finish, key, mouse_move, scroll, to_screen, wait, wait_until
from phosphor.editor import qt_app as q
from phosphor.engine.custom_shape import Drawing
from phosphor.engine.function_plot import PARAMETRIC_OBJECT
from phosphor.engine.recurrence import RECURRENCE_OBJECT
from phosphor.engine.transforms import FIELDS, MAP, NOISE, ROTATE


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.remember_recent = w.remember_workspace = False
w.apply_preferences(q.DEFAULT_PREFERENCES)
w.resize(1000, 700)
w.show()
w.show_panel(q.PANEL_SCENE)
panel = w.transform_panel
initial_settings = w.scene.settings
errors = []
w.error = lambda message: errors.append(str(message))
wait(100)


def fresh():
    w.scene.settings = replace(initial_settings, shapes=())
    w.scene.mode = 'drawing'
    w.scene.selected = -1
    w.clear_solos()
    w.sync()
    w.reset_scene_history()
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(0)


def native():
    assert app.platformName() == 'cocoa', 'needs native'
    bring_to_front(w)


def edit_menu():
    return next(a.menu() for a in w.menuBar().actions() if a.text() == 'Edit')


def label(action, expected):
    assert wait_until(lambda: action.text() == expected, 1200), (action.text(), expected, errors)
    assert action in edit_menu().actions() and action.isEnabled()


def number(kind, name):
    return panel.editors[kind][1][[field.name for field in FIELDS[kind]].index(name)]


def one_step(expected, edit):
    w.commit_scene_history(force=True)
    before = w.scene_snapshot()
    edit()
    label(w.undo_action, f'Undo {expected}')
    after = w.scene_snapshot()
    assert (before.settings, before.mode) != (after.settings, after.mode)
    w.shape_list.setFocus()
    w.undo_action.trigger()
    assert (w.scene.settings, w.scene.mode) == (before.settings, before.mode)
    label(w.redo_action, f'Redo {expected}')
    w.redo_action.trigger()
    assert (w.scene.settings, w.scene.mode) == (after.settings, after.mode)


def focused_size():
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(0)
    box = w.parameters['shape_size']
    w.panels[q.PANEL_SCENE].ensureWidgetVisible(box)
    box.setFocus()
    wait(50)
    return box


def drag_slider(slider):
    slider.setFocus()
    slider.setSliderDown(True)
    try:
        for fraction in (.25, .55, .8):
            slider.setValue(round(slider.minimum() + fraction * (slider.maximum() - slider.minimum())))
            wait(45)
    finally:
        slider.setSliderDown(False)


with check('u1-01'):
    native()
    w.add_object('Cube')
    label(w.undo_action, 'Undo Add object')
    w.shape_list.setFocus()
    key('z', 'cmd')
    assert not w.scene.settings.shapes
    label(w.redo_action, 'Redo Add object')
    key('z', 'shift+cmd')
    assert w.scene.shape.solid == 'Cube'
    focused_size()
    before = w.scene.shape.shape_size
    for _ in range(4):
        key('up')
    label(w.undo_action, 'Undo Resize object')
    assert w.scene.shape.shape_size > before
    key('z', 'cmd')
    assert w.scene.shape.shape_size == before
    label(w.undo_action, 'Undo Add object')

fresh()
with check('u1-02'):
    native()
    w.add_object('Cube')
    label(w.undo_action, 'Undo Add object')
    w.tick()
    _, centre, _ = w.handles[0]
    scope = w.host.view
    point = QPoint(round(centre[0]), round(centre[1]))
    before = (w.scene.shape.position_x, w.scene.shape.position_y)
    drag([to_screen(scope, point), to_screen(scope, point + QPoint(38, 23))])
    label(w.undo_action, 'Undo Move object')
    assert (w.scene.shape.position_x, w.scene.shape.position_y) != before
    key('z', 'cmd')
    assert (w.scene.shape.position_x, w.scene.shape.position_y) == before
    w.show_panel(q.PANEL_MIX)
    gain = w.scene.settings.drawing_gain
    drag_slider(w.parameters['drawing_gain'].slider)
    label(w.undo_action, 'Undo Change level')
    assert w.scene.settings.drawing_gain != gain
    key('z', 'cmd')
    assert w.scene.settings.drawing_gain == gain
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(1)
    panel.add(ROTATE)
    label(w.undo_action, 'Undo Add transform')
    stack = w.scene.shape.transforms
    drag_slider(number(ROTATE, 'z').slider.slider)
    label(w.undo_action, 'Undo Edit rotate')
    assert w.scene.shape.transforms != stack
    key('z', 'cmd')
    assert w.scene.shape.transforms == stack
    box = focused_size()
    before = w.scene.shape.shape_size
    mouse_move(*to_screen(box, box.rect().center()))
    scroll(0, 30, phase='began')
    scroll(0, 30, phase='changed')
    scroll(0, 0, phase='ended')
    scroll(0, 30, momentum='began')
    wait(100)
    scroll(0, 25, momentum='changed')
    scroll(0, 0, momentum='ended')
    label(w.undo_action, 'Undo Resize object')
    assert w.scene.shape.shape_size != before
    key('z', 'cmd')
    assert w.scene.shape.shape_size == before
    label(w.undo_action, 'Undo Add transform')

fresh()
with check('u1-03'):
    native()
    w.add_object('Cube')
    box = focused_size()
    before = w.scene.shape.shape_size
    mouse_move(*to_screen(box, box.rect().center()))
    for _ in range(3):
        scroll(0, 1, pixels=False)
    label(w.undo_action, 'Undo Resize object')
    changed = w.scene.shape.shape_size
    assert changed != before and box.hasFocus()
    key('z', 'cmd')
    assert w.scene.shape.shape_size == before and box.hasFocus()
    key('z', 'shift+cmd')
    assert w.scene.shape.shape_size == changed

fresh()
with check('u1-04'):
    w.add_object('Text')
    label(w.undo_action, 'Undo Add object')
    field = w.text_entry
    bring_to_front(w)
    field.setFocus()
    # Typing keeps its own undo only while the field has focus; an inactive window (another app
    # in front) leaves it without, which is a setup problem, not the app's.
    assert wait_until(field.hasFocus, 1000), 'the text field did not take focus (is another window in front?)'
    initial = field.text()
    QTest.keyClicks(field, 'Local')
    assert field.text() != initial and w.scene.shape.text == initial
    QTest.keyClick(field, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert field.text() == initial and w.scene.shape.solid == 'Text'
    QTest.keyClick(field, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert wait_until(lambda: not w.scene.settings.shapes, 1000)

fresh()
with check('u1-05'):
    w.add_object('Cube')
    one_step('Change shape type', lambda: w.edit('solid', 'Tetrahedron'))
    one_step('Edit path', lambda: w.path_fields['path_start'].make_varying('.25'))
    w.add_object(PARAMETRIC_OBJECT)
    w.function_panel.add_variable()
    one_step('Edit equations', lambda: w.function_panel.variable_value_edited(0, 4.))
    w.add_object(RECURRENCE_OBJECT)
    one_step('Edit recurrence', lambda: w.recurrence_panel.order.setValue(w.recurrence_panel.order.value() + 1))
    w.add_object('Text')
    one_step('Edit text', lambda: w.edit('text', 'Undo smoke'))
    one_step('Mute object', lambda: w.toggle_objects('mute', w.scene.selected))
    w.scene_sections.setCurrentIndex(1)
    one_step('Add transform', lambda: panel.add(MAP))
    one_step('Edit Map', lambda: number(MAP, 'x').make_varying('x+y'))
    one_step('Add transform', lambda: panel.add(NOISE))
    panel.select(1)
    one_step('Edit Noise', lambda: panel.noise_rate.setCurrentIndex((panel.noise_rate.currentIndex() + 1) % panel.noise_rate.count()))
    panel.select(1)
    one_step('Reorder transforms', lambda: panel.action('up'))
    one_step('Bypass transform', lambda: panel.list.itemWidget(panel.list.item(0)).power.click())
    panel.select(0)
    one_step('Remove transform', lambda: panel.action('remove'))
    one_step('Change tempo', lambda: w.edit('bpm', 97.))
    one_step('Change source', lambda: w.edit('source', q.FREQUENCY_SOURCE))
    one_step('Change scale', lambda: w.edit('scale_root', w.scene.settings.scale_root + 1))
    one_step('Change listening mode', lambda: w.edit('mode', 'Original audio'))

fresh()
with check('u1-06'):
    w.add_object('Cube')
    w.edit('position_x', -.35)
    w.add_object('Text')
    w.select_shape(0)
    wait(50)
    w.tick()
    before = next(center.copy() for index, center, _ in w.handles if index == 0)
    w.remove_button.click()
    label(w.undo_action, 'Undo Delete object')
    w.undo()
    w.tick()
    assert w.scene.selected == w.shape_list.currentRow() == 0
    assert np.allclose(before, next(center for index, center, _ in w.handles if index == w.scene.selected))
    w.toggle_objects('solo', 0)
    solo = set(w.solo_ids)
    assert solo
    w.edit('bpm', 97.)
    label(w.undo_action, 'Undo Change tempo')
    w.undo()
    assert w.solo_ids == solo
    w.add_object('Tetrahedron')
    label(w.undo_action, 'Undo Add object')
    w.clear_solos()
    w.toggle_objects('solo', 2)
    assert w.solo_ids
    w.undo()
    assert not w.solo_ids and len(w.scene.settings.shapes) == 2

fresh()
with check('u1-07'):
    initial = Drawing('Triangle', ((1, -.5, -.5), (2, .5, -.5), (3, 0., .5)),
                      ((1, 2), (2, 3), (3, 1)))
    w.scene.add_drawing(initial)
    w.sync()
    label(w.undo_action, 'Undo Add object')
    w.edit_shape_button.click()
    builder = w.builder
    builder.live.setChecked(False)
    builder.set_tool('Select')
    wait(70)

    def move_node(index, delta):
        node = builder.drawing.nodes[index]
        start = QPoint(*map(round, builder.canvas.pixel(node[1:])))
        end = start + delta
        QTest.mousePress(builder.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
        QTest.mouseMove(builder.view, end, 25)
        QTest.mouseRelease(builder.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)

    move_node(0, QPoint(-18, 10))
    first = builder.drawing
    assert first != initial
    builder.apply_button.click()
    wait(450)
    assert w.scene_history.undo_label == 'Edit drawing'
    move_node(2, QPoint(25, 12))
    second = builder.drawing
    assert second != first
    QTest.keyClick(builder.apply_button, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert builder.drawing == first
    QTest.keyClick(builder.apply_button, Qt.Key.Key_Z,
                   Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert builder.drawing == second
    builder.apply_button.click()
    wait(60)
    assert w.leave_builder() and w.scene.shape.custom == second
    label(w.undo_action, 'Undo Edit drawing')
    w.undo()
    assert w.scene.shape.custom == first
    label(w.undo_action, 'Undo Edit drawing')
    w.undo()
    assert w.scene.shape.custom == initial

fresh()
with tempfile.TemporaryDirectory() as folder:
    with check('u1-08'):
        w.add_object('Cube')
        first = Path(folder) / 'first.scene.json'
        second = Path(folder) / 'second.scene.json'
        w.sandbox_scene.path = first
        assert w.save_scene() and not w.windowTitle().startswith('*')
        w.edit('shape_size', .7)
        label(w.undo_action, 'Undo Resize object')
        assert w.windowTitle().startswith('*')
        w.undo()
        assert not w.windowTitle().startswith('*')
        w.redo()
        assert w.windowTitle().startswith('*')
        w.sandbox_scene.save(second)
        w.open_scene_path(str(first))
        assert w.sandbox_scene.path == first and not w.undo_action.isEnabled()

fresh()
with check('u1-11'):
    w.add_object('Cube')
    label(w.undo_action, 'Undo Add object')
    w.edit('bpm', 101.)
    label(w.undo_action, 'Undo Change tempo')
    w.set_workspace(q.COMPOSER)
    assert not w.undo_action.isEnabled()
    w.add_object('Text')
    assert wait_until(w.undo_action.isEnabled, 1000)
    composer_label = w.undo_action.text()
    assert composer_label == 'Undo Edit scene'
    w.set_workspace('Sandbox')
    label(w.undo_action, 'Undo Change tempo')
    w.undo()
    label(w.undo_action, 'Undo Add object')
    w.set_workspace(q.COMPOSER)
    assert w.undo_action.text() == composer_label and w.scene.shape.solid == 'Text'

w.timer.stop()
w.shutdown_audio()
w.force_close = True
w.release_views()
w.close()
finish()
