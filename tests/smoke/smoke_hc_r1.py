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
from PySide6.QtWidgets import QApplication, QMenu

from _handcheck import bring_to_front, check, finish, hover, mouse_move, to_screen, wait, wait_until
from phosphor.editor import qt_app as q
from phosphor.editor.composer_view import TRANSFORM_ROLL
from phosphor.engine.composition import Note, render_song
from phosphor.engine.custom_shape import Drawing
from phosphor.engine.function_plot import PARAMETRIC_OBJECT
from phosphor.engine.lane_access import blocks, get_points
from phosphor.engine.signal_engine import posed_object
from phosphor.engine.transforms import SPIN, Param


def tree(menu):
    children = {child.title(): child for child in menu.findChildren(QMenu) if child.parent() is menu}
    return [(action.text(), tree(children[action.text()]) if action.text() in children else None)
            for action in menu.actions() if action.text()]


def leaf(menu, title):
    for action in menu.actions():
        if action.text() == title:
            return action
    for child in menu.findChildren(QMenu):
        if child.parent() is menu and (action := leaf(child, title)) is not None:
            return action
    return None


def replace_menu(row):
    menu = w.build_object_menu(row)
    submenu = menu.findChild(QMenu, 'replace_menu')
    assert submenu is not None and submenu.title() == 'Replace'
    return menu, submenu


def choose(row, title):
    menu, swap = replace_menu(row)
    choice = leaf(swap, title)
    assert choice is not None and choice.isEnabled(), title
    choice.trigger()
    menu.deleteLater()
    wait(35)


def open_replace():
    menu, swap = replace_menu(0)
    row = w.shape_list.visualItemRect(w.shape_list.item(0)).center()
    # Put the pointer where the right-click was (see hover): a pointer left on Replace by the
    # previous menu would never open the submenu.
    mouse_move(*to_screen(w.shape_list.viewport(), row))
    wait(40)
    menu.popup(w.shape_list.viewport().mapToGlobal(row))
    try:
        assert wait_until(menu.isVisible, 1500)
        action = next(action for action in menu.actions() if action.text() == 'Replace')
        hover(menu, action)
        assert wait_until(swap.isVisible, 2000), 'Replace did not open on hover'
    except Exception:
        menu.close()
        menu.deleteLater()
        raise
    return menu, swap


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.remember_recent = False
w.resize(1000, 700)
w.show()
w.show_panel(q.PANEL_SCENE)
w.add_object('Cube')
wait(100)

with check('r1-01'):
    for palette in ('Green monochrome', 'Amber'):
        w.apply_preferences(dict(w.preferences, style='Classic', palette=palette))
        menu, swap = replace_menu(0)
        try:
            assert tree(swap) == tree(w.add_button.menu())
            cube = leaf(swap, 'Cube')
            assert cube is not None and cube.isChecked() and not cube.isEnabled()
        finally:
            menu.deleteLater()
        if app.platformName() == 'cocoa':
            bring_to_front(w)
            menu, swap = open_replace()
            try:
                menu.close()
                assert wait_until(lambda: not swap.isVisible(), 1500), 'Replace stayed open'
            finally:
                menu.close()
                menu.deleteLater()
    assert app.platformName() == 'cocoa', 'needs native'

with check('r1-11'):
    assert app.platformName() == 'cocoa', 'needs native'
    bring_to_front(w)
    menu, swap = open_replace()
    try:
        for popup in (menu, swap):
            assert popup.screen().availableGeometry().contains(popup.frameGeometry()), popup.title()
    finally:
        menu.close()
        menu.deleteLater()

with check('r1-04'):
    w.add_object('Text')
    w.add_object('Octahedron')
    w.select_shape(0)
    wait(40)
    rows = w.shape_list
    QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     rows.visualItemRect(rows.item(0)).center())
    QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier,
                     rows.visualItemRect(rows.item(2)).center())
    assert sorted(rows.row(item) for item in rows.selectedItems()) == [0, 1, 2]
    before = w.scene.settings.shapes
    menu, swap = replace_menu(1)
    leaf(swap, 'Tetrahedron').trigger()
    menu.deleteLater()
    wait(40)
    assert [shape.solid for shape in w.scene.settings.shapes] == ['Tetrahedron'] * 3
    assert w.undo_action.text() == 'Undo Replace object'
    w.undo_action.trigger()
    wait(40)
    assert w.scene.settings.shapes == before

with check('r1-02'):
    w.select_shape(0)
    w.edit('position_x', .32)
    w.edit('position_y', -.21)
    w.edit('shape_size', .65)
    w.transform_panel.add(SPIN)
    w.transform_panel.param_edited('z', Param(.4))
    before = w.scene.shape
    choose(0, 'Text')
    text = w.scene.shape
    assert text.text == 'HELLO' and text.solid == 'Text'
    assert (text.position_x, text.position_y, text.shape_size, text.transforms) == (
        before.position_x, before.position_y, before.shape_size, before.transforms)
    assert not np.allclose(posed_object(0., text)[0], posed_object(.3, text)[0])
    assert w.undo_action.text() == 'Undo Replace object'
    QTest.keyClick(w.shape_list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert w.scene.shape == before

with check('r1-06'):
    choose(0, 'Custom shape…')
    assert w.building and w.builder.drawing == Drawing()
    original = w.scene.shape
    w.builder.live.setChecked(False)
    w.builder.set_tool('Polyline')
    for point in ((-.5, -.4), (.5, -.4), (0., .5), (-.5, -.4)):
        pixel = QPoint(*map(round, w.builder.canvas.pixel(point)))
        QTest.mouseClick(w.builder.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pixel)
    triangle = w.builder.drawing
    assert not w.builder.pending and len(triangle.nodes) == len(triangle.edges) == 3
    w.builder.apply_button.click()
    assert w.leave_builder() and w.scene.shape.custom == triangle
    assert w.scene.shape.position_x == original.position_x
    choose(0, 'Cube')
    choose(0, 'Custom shape…')
    assert not w.building and w.scene.shape.custom == triangle

with check('r1-07'):
    choose(0, 'Text')
    w.edit('text', 'Saved while parked')
    choose(0, 'Cube')
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'parked.scene.json'
        w.sandbox_scene.path = path
        assert w.save_scene()
        w.open_scene_path(str(path))
        assert w.scene.shape.solid == 'Cube'
        choose(0, 'Text')
        assert w.scene.shape.text == 'Saved while parked'

with check('r1-09'):
    w.remember_workspace = False
    w.set_workspace(q.COMPOSER)
    w.add_object(PARAMETRIC_OBJECT)
    w.function_panel.add_variable()
    w.function_panel.automate.emit('a', True)
    wait(40)
    key = ('variable', 0, 'a')
    assert get_points(w.project.clips[w.clip_index], key)
    presets = w.function_panel.presets
    w.function_panel.load_preset(next(i for i in range(presets.count())
                                      if presets.itemData(i) == ('builtin', 'Rose (k petals)')))
    wait(40)
    clip = w.project.clips[w.clip_index]
    plot = clip.settings.shapes[0].plot
    assert [variable.name for variable in plot.variables] == ['k']
    assert 'k' in plot.x and w.function_panel.plot == plot
    assert not blocks(clip) and not clip.settings.shapes[0].lanes

with check('r1-08'):
    # Use the preset's k in the actual path so edits to its lane have an audible XY effect.
    key = ('variable', 0, 'k')
    parked = ('parked', 0, 'k')
    w.function_panel.automate.emit('k', True)
    w.set_project(replace(w.project, notes=(Note(0., 4., 57),)))
    timeline = w.composer_panel.timeline
    first = ((1., .2, 'linear'), (3., .5, 'linear'))
    timeline.set_lane(key, first)
    choose(0, 'Cube')
    times = np.arange(12000) / 48000
    machine = replace(w.output_settings(), sample_rate=48000, motion_time_offset=0.)
    before = render_song(times, w.output_project(), machine)
    assert get_points(w.project.clips[0], parked) == first
    timeline.set_roll(TRANSFORM_ROLL)
    timeline.lane_scroll = 0
    wait(50)
    assert [block.title for block in timeline.lane_blocks()] == ['Cube › Parked variables']
    rect = timeline.block_rect(0)
    start = timeline.node_points(rect, first)[0].toPoint()
    end = QPoint(start.x(), round(timeline.gain_y(rect, .8)))
    assert timeline.rect().contains(start) and timeline.rect().contains(end), (start, end)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(timeline, end)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    second = get_points(w.project.clips[0], parked)
    assert second[0][0] == first[0][0] and second[0][1] > .6 and second[1:] == first[1:], second
    assert np.any(before) and np.array_equal(before, render_song(times, w.output_project(), machine))
    choose(0, 'Parametric equation')
    assert get_points(w.project.clips[0], key) == second
    after = render_song(times, w.output_project(), machine)
    timeline.set_lane(key, first)
    assert not np.allclose(after, render_song(times, w.output_project(), machine))
    choose(0, 'Cube')
    menu = timeline.build_node_menu(parked, first, 0)
    next(action for action in menu.actions() if action.text().startswith('Remove automation of ')).trigger()
    assert not blocks(w.project.clips[0])

w.timer.stop()
w.shutdown_audio()
w.force_close = True
w.release_views()
w.close()
finish()
