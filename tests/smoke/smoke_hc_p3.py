import _path  # noqa: F401
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication
from _handcheck import check, finish, wait, wait_until
from phosphor.editor import qt_app as q
import re
from unittest import SkipTest

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtTest import QTest
from _handcheck import bring_to_front, click, key, native_drag, to_screen
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor.browser_panel import PATH
from phosphor.editor.composer_view import NOTE_ROLL
from phosphor.engine.lane_access import get_points
from phosphor.engine.transforms import ROTATE
from phosphor.storage.app_files import read_preferences
from tests.unit.mesh_files import write_cube_files

LEFT = Qt.MouseButton.LeftButton
SHIFT = Qt.KeyboardModifier.ShiftModifier
NO_MODS = Qt.KeyboardModifier.NoModifier


def require_native():
    if QGuiApplication.platformName() != 'cocoa':
        raise SkipTest('needs native Cocoa input')


def qt_drag(widget, start, end, modifiers=NO_MODS):
    QTest.mousePress(widget, LEFT, modifiers, start)
    QTest.mouseMove(widget, (start + end) / 2, 30)
    QTest.mouseMove(widget, end, 30)
    QTest.mouseRelease(widget, LEFT, modifiers, end)
    wait(80)


def list_drop(page, item, target, point):
    widget = page.list
    assert item is not None
    widget.scrollToItem(item)
    wait(50)
    start = to_screen(widget.viewport(), widget.visualItemRect(item).center())
    end = to_screen(target, point)
    native_drag((start, end))


def reorder(widget):
    # Let a pending layout pass settle first: selecting an object can move the list (the
    # transform panel's editors change height), and a drag aimed at the old place misses it.
    wait(150)
    first = widget.visualItemRect(widget.item(0))
    second = widget.visualItemRect(widget.item(1))
    viewport = widget.viewport()
    start = QPoint(first.left() + 60, first.center().y())
    end = QPoint(second.left() + 60, second.bottom())
    native_drag((to_screen(viewport, start), to_screen(viewport, end)))


class LabelPainter(QPainter):
    """Record the rectangles submitted by the timeline's real paint methods."""

    def __init__(self, image):
        super().__init__(image)
        self.labels = {}

    def drawText(self, *args):
        if len(args) == 3 and hasattr(args[0], 'right'):
            self.labels[args[2]] = args[0].right()
        return super().drawText(*args)


def gutter_labels(view, paint):
    image = QImage(view.size(), QImage.Format.Format_ARGB32_Premultiplied)
    painter = LabelPainter(image)
    try:
        painter.setFont(view.font())
        paint(painter, {name: QColor(color) for name, color in view.colors.items()})
        return painter.labels
    finally:
        painter.end()


q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    if QGuiApplication.platformName() == 'cocoa':
        screen = w.screen().availableGeometry()
        w.resize(min(1400, screen.width()), min(950, screen.height()))
        w.move(screen.topLeft())
    else:
        w.resize(1400, 950)
    w.show()
    wait(100)
    try:
        root = Path(folder)
        w.audio.device = SimulatedDevice(48000)
        w.apply_preferences(dict(w.preferences, browser_folder=folder, browser_shown=False,
                                 roll_gutter=104, roll_audio_gain_lane=False, display_rate='60 Hz'))
        w.warn = lambda *_: None
        errors = []
        w.error = lambda error: errors.append(str(error))

        def library(index):
            if not w.left_panel.isVisible():
                w.show_left_page('browser')
            w.browser.tabs.setCurrentIndex(index)
            wait(100)

        def file_item(page, path):
            return next((page.list.item(i) for i in range(page.list.count())
                         if str(page.list.item(i).data(PATH)) == str(path)), None)

        with check('p3dnd-01'):
            require_native()
            model = next(p for p in write_cube_files(folder) if p.suffix == '.obj')
            library(4)
            assert wait_until(lambda: file_item(w.browser.models, model) is not None, 3000)
            model_pickers = []
            original = w.model_import_dialog

            def import_model(*args):
                dialog = original(*args)
                model_pickers.append(dialog.windowTitle())
                QTimer.singleShot(50, dialog.accept)
                return dialog

            w.model_import_dialog = import_model
            w.model_notes = lambda *_: None
            try:
                for popout in (False, True):
                    if popout:
                        w.pop_out()
                        screen = w.screen().availableGeometry()
                        w.monitor_window.resize(440, 380)
                        w.monitor_window.move(screen.right() - 460, screen.top() + 100)
                        wait(150)
                    bring_to_front(w)
                    if popout:
                        w.monitor_window.raise_()
                        wait(100)
                    target = w.host.view
                    point = QPoint(target.width() // 2, target.height() // 2)
                    for tab, page, name, expected in (
                            (2, w.browser.equations, None, q.PARAMETRIC_OBJECT),
                            (5, w.browser.objects, 'Cube', 'Cube'),
                            (4, w.browser.models, model, q.MODEL_OBJECT),
                            (3, w.browser.transforms, '3D Turntable', None)):
                        library(tab)
                        if tab == 2:
                            item = next(page.list.item(i) for i in range(page.list.count())
                                        if (data := page.list.item(i).data(PATH)) and data[0] == 'parametric')
                        elif tab == 4:
                            item = file_item(page, name)
                        else:
                            item = page.item_named(name)
                        before = w.scene.settings.shapes
                        list_drop(page, item, target, point)
                        if expected is None:
                            assert w.scene.settings.shapes == before
                        else:
                            assert wait_until(lambda: len(w.scene.settings.shapes) == len(before) + 1, 3000), (
                                popout, tab, errors)
                            assert w.scene.shape.solid == expected
                assert len(model_pickers) == 2, model_pickers
            finally:
                w.model_import_dialog = original
                w.pop_in()

        with check('p3dnd-02'):
            require_native()
            w.show_panel(q.PANEL_SCENE)
            w.add_object('Cube')
            w.add_object('Octahedron')
            w.select_shape(0)
            w.scene_sections.setCurrentIndex(1)
            library(3)
            page = w.browser.transforms
            first = w.scene.shape
            viewport = w.transform_panel.list.viewport()
            list_drop(page, page.item_named('3D Turntable'), viewport, viewport.rect().center())
            assert w.scene.shape.uid == first.uid and len(w.scene.shape.transforms) > len(first.transforms)
            w.scene_sections.setCurrentIndex(0)
            viewport = w.shape_list.viewport()
            second = w.scene.settings.shapes[1]
            list_drop(page, page.item_named('3D Turntable'), viewport, w.shape_list.visualItemRect(w.shape_list.item(1)).center())
            assert w.scene.shape.uid == second.uid and len(w.scene.shape.transforms) > len(second.transforms)
            before = w.scene.settings.shapes
            reorder(w.shape_list)
            assert w.scene.settings.shapes[:2] == (before[1], before[0])
            w.scene_sections.setCurrentIndex(1)
            w.select_shape(0)
            steps = w.scene.shape.transforms
            assert len(steps) >= 2
            reorder(w.transform_panel.list)
            assert w.scene.shape.transforms == (steps[1], steps[0], *steps[2:])

        with check('p3dnd-03'):
            require_native()
            path = root / 'Drop fixture.scene.json'
            w.sandbox_scene.save(path)
            w.set_workspace(q.COMPOSER)
            library(1)
            w.browser.library_here['scene'] = (path,)
            w.browser.fill_library(w.browser.scenes, 'scene')
            view = w.composer_panel.timeline
            before = w.project.clips
            beat = before[-1].end + 1.
            view.scroll = max(0., beat - 3.)
            point = QPoint(round(view.x_of(beat)), view.metrics.ruler_height + 6)
            list_drop(w.browser.scenes, file_item(w.browser.scenes, path), view, point)
            assert len(w.project.clips) == len(before) + 1
            clip = w.project.clips[-1]
            assert clip.start == beat and clip.name == 'Drop fixture', clip
            w.undo()
            assert w.project.clips == before

        def lane_fixture():
            w.set_workspace(q.COMPOSER)
            w.toggle_browser(False)
            w.show_panel(q.PANEL_SCENE)
            w.add_object('Cube')
            w.scene_sections.setCurrentIndex(1)
            w.transform_panel.add(ROTATE)
            view = w.composer_panel.timeline
            clip = w.project.clips[w.clip_index]
            view.scroll = clip.start
            view.scale = min(100., (view.width() - view.gutter - 60.) / clip.length)
            lane = ('transform', len(clip.settings.shapes) - 1, 0, 'z')
            original = ((.75, -.25, 'linear'), (1.5, 0., 'linear'), (2.25, .25, 'linear'))
            view.set_lane(lane, original)
            view.show_lane(lane)
            w.commit_history(force=True)
            wait(80)
            block_index = next(i for i, block in enumerate(view.lane_blocks()) if lane in block.keys)
            rect = view.block_rect(block_index)
            return view, lane, original, rect

        with check('p3box-01'):
            view, lane, original, rect = lane_fixture()
            nodes = [p.toPoint() for p in view.node_points(rect, original)]
            qt_drag(view, QPoint(nodes[0].x() - 20, nodes[2].y() - 12),
                    QPoint(nodes[2].x() + 20, nodes[0].y() + 12), SHIFT)
            assert view.picked_nodes(lane) == {0, 1, 2}
            for direction in (1, -1):
                start = view.node_points(rect, original)[1].toPoint()
                qt_drag(view, start, start + QPoint(direction * round((view.clip.length + 1.) * view.scale),
                                                    -direction * 120))
                moved = get_points(view.clip, lane)
                source = np.array([node[:2] for node in original])
                result = np.array([node[:2] for node in moved])
                np.testing.assert_allclose(np.diff(result, axis=0), np.diff(source, axis=0), atol=1e-9)
                if direction == 1:
                    assert moved[-1][0] == view.clip.length and moved[-1][1] == 1, moved
                else:
                    assert moved[0][0] == 0 and moved[0][1] == -1, moved
                view.setFocus()
                QTest.keyClick(view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                assert get_points(view.clip, lane) == original

        with check('p3box-02'):
            view, lane, original, rect = lane_fixture()
            x = round(view.x_of(view.clip.start + 3.))
            y = round(view.gain_y(rect, -.35))
            QTest.mouseClick(view, LEFT, SHIFT, QPoint(x, y))
            points = get_points(view.clip, lane)
            assert len(points) == len(original) + 1
            index = next(i for i, point in enumerate(points) if point not in original)
            point = view.node_points(rect, points)[index].toPoint()
            if index not in view.picked_nodes(lane):
                QTest.mouseClick(view, LEFT, NO_MODS, point)
            assert index in view.picked_nodes(lane)
            QTest.mouseClick(view, LEFT, SHIFT, point)
            assert index not in view.picked_nodes(lane) and get_points(view.clip, lane) == points

        with check('p3hud-01'):
            w.set_workspace('Sandbox')
            w.pop_in()
            for name in ('Cube', 'Octahedron', 'Tetrahedron', 'Icosahedron', 'Torus', 'Star (5-point)'):
                w.add_object(name)
            assert len(w.scene.settings.shapes) >= 6, errors
            w.performance_action.trigger()
            hud = w.performance_hud
            assert hud.isVisible() and w.performance_action.isChecked()
            initial = {label: widget.text() for label, widget in hud.values.items()}
            w.play()
            audio_label = hud.values['Audio block']
            assert wait_until(lambda: '%' in audio_label.text(), 4000), audio_label.text()
            wait(1000)
            share = int(re.search(r'\((\d+)%\)', audio_label.text())[1])
            assert share < 50, audio_label.text()
            assert hud.values['Audio write wait'].text() != '—'
            assert hud.values['Sample prep'].text() != '—'
            assert int(hud.values['Deferred frames'].text()) >= 0
            assert hud.values['Backend'].text() == w.backend
            assert hud.values['Hidden-line misses'].text() == '0'
            if QGuiApplication.platformName() == 'cocoa':
                assert hud.values['Frames'].text() != initial['Frames']
                assert hud.values['GPU upload'].text() != '—'
            status = re.search(r'Underruns: (\d+)', w.status.text())
            assert status and status[1] == hud.values['Underruns'].text()
            w.audio.stop()
            assert wait_until(lambda: audio_label.text() == '—', 2000)
            hud.close()
            assert not w.performance_action.isChecked()
            assert w.backend_label.isVisible()
            QTest.mouseClick(w.backend_label, LEFT)
            assert hud.isVisible() and w.performance_action.isChecked()
            hud.close()

        with check('p3hud-02'):
            require_native()
            w.performance_action.trigger()
            hud = w.performance_hud
            hud.move(w.mapToGlobal(QPoint(90, 140)))
            bring_to_front(w)
            click(*to_screen(w.status, w.status.rect().center()))
            assert hud.isVisible() and hud.devicePixelRatioF() >= 2
            assert QGuiApplication.topLevelAt(hud.frameGeometry().center()) is hud.windowHandle()
            before = w.scene.settings.shapes
            w.add_object('Cube')
            assert len(w.scene.settings.shapes) == len(before) + 1
            assert QGuiApplication.topLevelAt(hud.frameGeometry().center()) is hud.windowHandle()
            key('z', 'cmd')
            assert wait_until(lambda: w.scene.settings.shapes == before, 1500)
            hud.close()

        with check('p3gut-01'):
            w.set_workspace(q.COMPOSER)
            view, _lane, _original, _rect = lane_fixture()
            transform_roll = view.roll
            view.set_roll(NOTE_ROLL)
            w.vsplit.setSizes([280, 530])
            view.top_pitch = 78
            wait(100)
            w.apply_preferences(dict(w.preferences, roll_gutter=104))
            width = view.name_rect(view.track_row(0)).width()

            def label_edges():
                note_labels = gutter_labels(view, view.paint_static)
                pitches = [text for text in note_labels if re.fullmatch(r'C-?\d+', text)]
                assert pitches, note_labels
                view.set_roll(transform_roll)
                block_labels = gutter_labels(view, view.paint_lanes)
                view.set_roll(NOTE_ROLL)
                block = next((right for text, right in block_labels.items() if text.startswith('1. ')), None)
                assert block is not None, block_labels
                return (note_labels['Scenes'], note_labels[pitches[0]], block)

            labels = label_edges()
            def boundary():
                row = view.track_row(0)
                return next(QPoint(x, y) for y in range(int(row.top), int(row.top + row.height))
                            for x in range(view.gutter - 1, view.gutter - 4, -1) if view.on_gutter_edge(x, y))

            edge = boundary()
            qt_drag(view, edge, QPoint(330, edge.y()))
            assert view.gutter == 240 and view.name_rect(view.track_row(0)).width() - width == 136, (
                'widen', edge, view.gutter, view.name_rect(view.track_row(0)).width(), width)
            assert label_edges() == tuple(position + 136 for position in labels)
            edge = boundary()
            qt_drag(view, edge, QPoint(10, edge.y()))
            assert view.gutter == 64 and view.name_rect(view.track_row(0)).width() - width == -40, (
                'narrow', edge, view.gutter, view.name_rect(view.track_row(0)).width(), width)
            assert label_edges() == tuple(position - 40 for position in labels)
            QTest.mouseDClick(view, LEFT, NO_MODS, boundary())
            assert view.gutter == 104, ('double-click', view.gutter)
            edge = boundary()
            qt_drag(view, edge, edge + QPoint(52, 0))
            assert view.gutter == w.preferences['roll_gutter'] == 156, ('remember', view.gutter, w.preferences['roll_gutter'])
            w.save_preferences()
            with patch.object(q, 'read_preferences', lambda: read_preferences(root / 'preferences.json')):
                reopened = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=q.COMPOSER))
            try:
                assert reopened.composer_panel.timeline.gutter == 156, ('reopened', reopened.composer_panel.timeline.gutter)
            finally:
                reopened.force_close = True
                reopened.close()
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
