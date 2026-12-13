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
from unittest import SkipTest

import numpy as np
from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlContext, QQmlExpression
from PySide6.QtTest import QTest
from _handcheck import bring_to_front, key, native_drag, to_screen
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor.quick_add import DATA_ROLE, FILTERS
from phosphor.engine.transforms import ROTATE, SPIN


def native():
    if QGuiApplication.platformName() != 'cocoa':
        raise SkipTest('needs native Cocoa input and rendering')


def reorder(widget):
    viewport = widget.viewport()
    first = widget.visualItemRect(widget.item(0))
    last = widget.visualItemRect(widget.item(1))
    start = QPoint(first.left() + 60, first.center().y())
    end = QPoint(last.left() + 60, last.bottom() - 1)
    native_drag((to_screen(viewport, start), to_screen(viewport, end)))


def bench_target(host, name):
    """Find a point that the bench's own 3D picking sees as this control."""
    view = host.root_item.findChild(QObject, 'benchView3d')
    # The bench's View3D leaves its camera property unset (it renders with the scene's first
    # camera), so mapFrom3DScene returns (0, 0); project through that camera instead.
    camera = next(child for child in host.root_item.findChildren(QObject)
                  if child.metaObject().className().startswith('QQuick3DPerspectiveCamera'))
    context = QQmlContext(host.engine.rootContext())
    context.setContextProperty('probeView', view)
    context.setContextProperty('probeCamera', camera)
    misses = []
    # The camera eases between presets and follows the pointer (parallax), so a control can
    # still be moving after a click or a preset change: retry until the pick agrees.
    for attempt in range(30):
        if attempt:
            wait(100)
        if (point := _bench_point(host, view, context, name, misses)) is not None:
            return point
    raise AssertionError(f'Bench control is not pickable: {name} {misses[-3:]}')


def _bench_point(host, view, context, name, misses):
    for model in host.root_item.findChildren(QObject, name):
        context.setContextProperty('probeModel', model)
        expression = QQmlExpression(context, view, """
            (() => {
                // A knob's origin is its base, under the cap: try points up its axis too.
                for (let z of [0, 10, 20]) {
                    let n = probeCamera.mapToViewport(probeModel.mapPositionToScene(Qt.vector3d(0, 0, z)));
                    let p = Qt.point(n.x * probeView.width, n.y * probeView.height);
                    for (let dx of [0, -5, 5, -10, 10, -15, 15]) {
                        for (let dy of [0, -5, 5, -10, 10, -15, 15]) {
                            let hit = probeView.pick(p.x + dx, p.y + dy).objectHit;
                            if (hit && hit.objectName === probeModel.objectName)
                                return [Math.round(p.x + dx), Math.round(p.y + dy)].join(',');
                        }
                    }
                }
                let n = probeCamera.mapToViewport(probeModel.scenePosition);
                let h = probeView.pick(n.x * probeView.width, n.y * probeView.height).objectHit;
                return 'miss ' + Math.round(n.x * probeView.width) + ',' + Math.round(n.y * probeView.height) + ' ' + (h ? h.objectName || String(h) : 'nothing');
            })()
        """)
        value, _ = expression.evaluate()
        assert not expression.hasError(), expression.error().toString()
        if value.startswith('miss'):
            misses.append(value)
        elif value:
            point = QPoint(*map(int, value.split(',')))
            if 0 <= point.x() < host.view.width() and 0 <= point.y() < host.view.height():
                return point
    return None


def bench_drag(host, name, offset):
    point = bench_target(host, name)
    button = Qt.MouseButton.LeftButton
    modifier = Qt.KeyboardModifier.NoModifier
    QTest.mousePress(host.view, button, modifier, point)
    QTest.mouseMove(host.view, point + offset / 2, 35)
    QTest.mouseMove(host.view, point + offset, 35)
    QTest.mouseRelease(host.view, button, modifier, point + offset)


q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    if QGuiApplication.platformName() == 'cocoa':
        screen = w.screen().availableGeometry()
        w.resize(min(1200, screen.width()), min(800, screen.height()))
        w.move(screen.topLeft())
    else:
        w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        with check('v093-05'):
            w.add_object('Octahedron')
            assert w.scene.shape.solid == 'Octahedron'

            def choose(bucket, query, label=None):
                def drive(dialog):
                    dialog.show()
                    assert tuple(dialog._filter_buttons) == FILTERS
                    for name in FILTERS:
                        dialog._filter_buttons[name].click()
                        entries = {dialog.list.item(i).data(DATA_ROLE).bucket for i in range(dialog.list.count())}
                        assert entries == (set(FILTERS[1:]) if name == 'All' else {name}), (name, entries)
                    dialog._filter_buttons[bucket].click()
                    dialog.search.setFocus()
                    QTest.keyClicks(dialog.search, query)
                    entry = dialog.list.currentItem().data(DATA_ROLE)
                    if label is not None:
                        assert entry.label == label, entry
                    QTest.keyClick(dialog.search, Qt.Key.Key_Return)
                    assert dialog.chosen == entry
                    return dialog.result()
                w.run_dialog = drive
                w.quick_add_action.trigger()

            choose('Objects', 'cube', 'Cube')
            assert w.scene.shape.solid == 'Cube' and len(w.scene.settings.shapes) == 2
            choose('Transforms', 'spin', SPIN)
            assert [step.kind for step in w.scene.shape.transforms] == [SPIN]
            assert not w.scene.settings.shapes[0].transforms
            w.set_workspace(q.COMPOSER)
            choose('Equations', 'lissajous')
            assert w.scene.shape.plot is not None
            assert w.project.clips[w.clip_index].settings.shapes[-1] == w.scene.shape

        with check('v093-06'):
            native()
            w.set_workspace('Sandbox')
            w.show_panel(q.PANEL_SCENE)
            w.scene_sections.setCurrentIndex(0)
            bring_to_front(w)
            if len(w.scene.settings.shapes) < 2:
                w.add_object('Octahedron')
                w.add_object('Cube')
            before = w.scene.settings.shapes
            reorder(w.shape_list)
            assert wait_until(lambda: w.scene.settings.shapes == (before[1], before[0], *before[2:]), 1500)
            key('z', 'cmd')
            assert wait_until(lambda: w.scene.settings.shapes == before, 1000)
            w.select_shape(0)
            w.scene_sections.setCurrentIndex(1)
            w.transform_panel.add(ROTATE)
            w.transform_panel.add(SPIN)
            wait(100)
            steps = w.scene.shape.transforms
            assert len(steps) == 2
            reorder(w.transform_panel.list)
            assert wait_until(lambda: w.scene.shape.transforms == steps[::-1], 1500)
            key('z', 'cmd')
            assert wait_until(lambda: w.scene.shape.transforms == steps, 1000)
            w.solo_transform(0)
            assert w.solo_pill.isVisible() and w.any_solo()
            w.solo_pill.click()
            assert not w.any_solo() and not w.solo_pill.isVisible()

        with check('v093-07'):
            native()
            w.set_workspace('Sandbox')
            w.audio.device = SimulatedDevice(48000)
            w.apply_preferences(dict(w.preferences, graphics_quality='High'))
            if not w.scene.settings.shapes:
                w.add_object('Cube')
            errors = []
            w.error = lambda error: errors.append(str(error))
            bring_to_front(w)
            key('3', 'control+cmd')
            assert wait_until(lambda: w.desk3d, 5000), errors
            host = w.desk3d_host
            controller = host.controller
            w.play()
            assert wait_until(lambda: w.audio.frames > 9600 and controller.crtEnergy > .001, 5000), errors
            assert w.host is host.crt_host and w.host.view.isVisible() and not w.sweep_mode
            assert np.ptp(host.scope.signal, axis=0).max() > .05
            fresh_windows = w.fresh_playback_windows
            assert wait_until(lambda: w.fresh_playback_windows >= fresh_windows + 3, 2000)
            assert not host.view.grabWindow().isNull()
            controller.setCameraPreset(2)
            wait(550)
            if not w.sweep_mode:
                QTest.mouseClick(host.view, Qt.MouseButton.LeftButton, pos=bench_target(host, 'btn_view'))
            assert w.sweep_mode
            gain, time = controller.gainX, controller.lcdTimeWin
            for name in ('knob_gain_x', 'knob_time_win'):
                offset = 55 if controller.getKnob(name) > .5 else -55
                bench_drag(host, name, QPoint(0, offset))
            assert controller.gainX != gain and controller.lcdTimeWin != time
            controller.setCameraPreset(0)
            wait(550)
            QTest.mouseClick(host.view, Qt.MouseButton.LeftButton, pos=bench_target(host, 'btn_power'))
            assert wait_until(lambda: controller.crtScaleY < .5, 2000)
            assert wait_until(lambda: controller.crtPowerLevel == 0, 2000)
            QTest.mouseClick(host.view, Qt.MouseButton.LeftButton, pos=bench_target(host, 'btn_power'))
            assert wait_until(lambda: 0 < controller.crtPowerLevel < 1, 2000)
            assert wait_until(lambda: controller.crtPowerLevel == 1, 3500)
            plug = controller.cables[0].plug_pos.copy()
            bench_drag(host, 'plug_ch1', QPoint(80, 45))
            assert np.linalg.norm(controller.cables[0].plug_pos - plug) > 1.
            key('escape')
            assert wait_until(lambda: not w.desk3d and w.host is w.main_host and w.main_host.view.isVisible(), 3000)
            w.audio.stop()
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
