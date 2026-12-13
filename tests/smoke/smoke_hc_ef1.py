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
from dataclasses import replace
from unittest import SkipTest

import numpy as np
import soundfile
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QContextMenuEvent, QGuiApplication
from PySide6.QtWidgets import QMenu
from _handcheck import bring_to_front, drag, key, mouse_move, to_screen
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.engine.custom_shape import CUSTOM_OBJECT, Drawing
from phosphor.engine.model_object import Model
from phosphor.engine.trace_geometry import bake_frames
from phosphor.engine.transforms import ROTATE
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT, TraceSettings, make_trace
from phosphor.editor.video_export import find_ffmpeg
from tests.fixtures.video_frames import moving_shapes
from video_fixture import write_test_video

LEFT = Qt.MouseButton.LeftButton


def native():
    if QGuiApplication.platformName() != 'cocoa':
        raise SkipTest('needs native Cocoa input')


def replace_action(window, row, title):
    menu = window.build_object_menu(row)
    submenu = menu.findChild(QMenu, 'replace_menu')
    action = next(action for child in [submenu, *submenu.findChildren(QMenu)]
                  for action in child.actions() if action.text() == title)
    return menu, action


q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        w.audio.device = SimulatedDevice(48000)
        with check('ef1-01'):
            root = Path(folder)
            tone = .2 * np.sin(2 * np.pi * 220 * np.arange(48000 * 4) / 48000)
            soundfile.write(root / 'preview.wav', np.column_stack((tone, tone)), 48000)
            w.apply_preferences(dict(w.preferences, browser_folder=str(root), browser_shown=False))
            browser = w.bar_buttons[q.BROWSER]
            effects = w.bar_buttons[q.EFFECTS]
            browser.click()
            assert w.left_panel.isVisible() and w.left_panel.stack.currentWidget() is w.browser
            w.browser.start_preview(root / 'preview.wav')
            assert wait_until(lambda: w.audio.preview_running, 5000)
            effects.click()
            assert w.left_panel.stack.currentWidget() is w.effects_panel and w.audio.preview_running
            effects.click()
            assert not w.left_panel.isVisible()
            native()
            bring_to_front(w)
            key('b', 'cmd')
            assert w.left_panel.isVisible() and w.left_panel.stack.currentWidget() is w.browser
            w.browser.start_preview(root / 'preview.wav')
            assert wait_until(lambda: w.audio.preview_running, 5000)
            key('b', 'shift+cmd')
            assert w.left_panel.stack.currentWidget() is w.effects_panel and w.audio.preview_running
            key('b', 'shift+cmd')
            assert not w.left_panel.isVisible()
            key('b', 'cmd')
            key('b', 'cmd')
            assert not w.left_panel.isVisible()

        with check('ef1-02'):
            drawing = Drawing('Triangle', ((0, -.6, -.4), (1, .6, -.4), (2, 0, .6)),
                              ((0, 1), (1, 2), (2, 0)))
            w.add_object('Cube')
            menu, action = replace_action(w, 0, 'Custom shape…')
            action.trigger()
            w.builder.begin(drawing)
            w.builder.apply()
            assert w.leave_builder()
            w.scene.change('position_x', .38)
            w.scene.change('position_y', -.21)
            w.scene.change('shape_size', .65)
            w.transform_panel.add(ROTATE)
            lane = ((0., 1., 'hold'), (1., 0., 'hold'))
            w.scene.change('lanes', (('on', lane), ('shape_size', ((0., .65, 'linear'), (1., .8, 'linear')))))
            w.sync()
            w.commit_history(force=True)
            before = w.scene.shape
            assert before.solid == CUSTOM_OBJECT and before.transforms and before.lanes
            changed = replace(drawing, name='Other drawing')
            w.choose_svg = lambda: changed
            menu, action = replace_action(w, 0, 'SVG drawing…')
            action.trigger()
            assert w.scene.shape == replace(before, custom=changed)
            w.undo()
            assert w.scene.shape == before and w.redo_action.text() == 'Redo Replace object'
            menu, action = replace_action(w, 0, 'Custom shape…')
            action.trigger()
            assert w.builder.drawing == drawing and w.leave_builder()
            for title in ('Cube', 'Parametric equation', 'Text'):
                menu, action = replace_action(w, 0, title)
                action.trigger()
                menu, action = replace_action(w, 0, title)
                assert action.isChecked() and not action.isEnabled(), title

            vertices = ((-.5, 0., 0.), (.5, 0., 0.))
            model = Model('Original', vertices, ((0, 1),))
            report = SimpleNamespace()
            w.model_notes = lambda *_: None
            w.choose_model = lambda: ('fixture.obj', None, (model, report))
            menu, action = replace_action(w, 0, '3D model…')
            action.trigger()
            before = w.scene.shape
            assert before.model is model and before.transforms and before.lanes
            other = replace(model, name='Replacement')
            w.choose_model = lambda: ('replacement.obj', None, (other, report))
            menu, action = replace_action(w, 0, '3D model…')
            assert action.isChecked() and action.isEnabled()
            action.trigger()
            assert w.scene.shape == replace(before, model=other)
            w.undo()
            assert w.scene.shape == before and w.redo_action.text() == 'Redo Replace object'

            video = Path(folder) / 'trace.avi'
            ffmpeg = find_ffmpeg()
            if ffmpeg is None:
                raise SkipTest('needs ffmpeg for same-type video trace')
            write_test_video(video, frames=12, fps=12, width=96, height=64)
            settings = TraceSettings(points=128, max_strokes=2)
            bake = bake_frames(moving_shapes(13, 96, 64), 12., settings)
            trace = make_trace(str(video), video.name, video.stat().st_size, '', 0., 1., 12., settings, bake)
            assert w.apply_replace([0], VIDEO_TRACE_OBJECT, trace=trace)
            before = w.scene.shape
            menu, action = replace_action(w, 0, 'Video trace…')
            assert action.isChecked() and action.isEnabled()
            action.trigger()
            tracer = w.video_tracer
            assert tracer.isVisible() and tracer.target.trace is trace and tracer.target.rows == (0,)
            assert tracer.wait_idle(10)
            revised_frames = moving_shapes(13, 96, 64)[::-1]
            revised_bake = bake_frames(revised_frames, 12., settings)
            changed_trace = make_trace(str(video), 'Replacement trace.avi', video.stat().st_size, '',
                                       0., 1., 12., settings, revised_bake)
            assert changed_trace.key != trace.key
            assert w.tracer_baked(changed_trace, tracer.target, False)
            assert w.scene.shape == replace(before, trace=changed_trace)
            w.undo()
            assert w.scene.shape == before and w.redo_action.text() == 'Redo Replace object'
            tracer.close()

        with check('ef1-03'):
            native()
            w.add_object('Cube')
            w.scene.change('position_x', .88)
            w.scene.change('position_y', .72)
            w.scene.change('shape_size', .25)
            w.sync()
            w.reveal_handles()
            w.overlay(0.)
            view = w.host.view
            assert view.devicePixelRatio() >= 2
            index, centre, corner = next(handle for handle in w.handles if handle[0] == w.scene.selected)
            radius = .45 * min(w.host.scope.width(), w.host.scope.height()) * w.scene.settings.drawing_gain * .25
            np.testing.assert_allclose(corner, centre - radius, atol=.01)
            assert corner[0] > w.host.scope.width() / 2 and corner[1] < w.host.scope.height() / 2
            buttons = w.corner_buttons
            controls = QRectF(buttons.x(), buttons.y(), buttons.width(), buttons.height())
            handle = QRectF(corner[0] - 8, corner[1] - 8, 16, 16)
            assert not handle.intersects(controls), (handle, controls)
            bring_to_front(w)
            start = to_screen(view, QPoint(*map(round, corner)))
            bigger = (start[0] - 25, start[1] - 25)
            drag((start, bigger))
            assert w.scene.shape.shape_size > .25
            drag((bigger, start))
            assert abs(w.scene.shape.shape_size - .25) < .03

        with check('ef1-04'):
            w.apply_preferences(dict(w.preferences, roll_audio_gain_lane=False, roll_audio_lane='gain'))
            w.set_workspace(q.COMPOSER)
            view = w.composer_panel.timeline
            button = view.audio_gain_button
            assert button.text() == 'Gain ▾'
            button.click()
            menu = view.audio_lane_menu
            assert menu.isVisible()
            assert [a.text() for a in menu.actions()] == ['Gain', 'Pan', 'Phase']
            menu.actions()[1].trigger()
            menu.hide()
            assert view.roll_audio_gain_lane and view.roll_audio_lane == 'pan' and button.text() == 'Pan ▾'
            point = button.rect().center()
            app.sendEvent(button, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, button.mapToGlobal(point)))
            menu = view.audio_lane_menu
            assert menu.isVisible() and [a.text() for a in menu.actions()] == ['Gain', 'Pan', 'Phase']
            assert [a.isChecked() for a in menu.actions()] == [False, True, False]
            menu.actions()[1].trigger()
            menu.hide()
            assert not view.roll_audio_gain_lane

        with check('ef1-05'):
            native()
            w.set_workspace('Sandbox')
            w.add_object('Cube')
            w.play()
            assert w.audio.running
            for popout in (False, True):
                if popout:
                    w.set_trace_fullscreen(True)
                    window = w.monitor_window
                else:
                    w.set_immersive(True)
                    window = w
                bring_to_front(window)
                wait(450)
                hider = window.cursor_hider
                view = w.host.view
                x, y = to_screen(view, QPoint(view.width() // 2, view.height() // 2))
                for i in range(8):
                    mouse_move(x + i * 6, y)
                    wait(450)
                    assert not hider.hidden and view.cursor().shape() != Qt.CursorShape.BlankCursor
                wait(2200)
                assert not hider.hidden
                assert wait_until(lambda: hider.hidden, 1200)
                assert view.cursor().shape() == Qt.CursorShape.BlankCursor
                frames = w.frame_count
                wait(400)
                assert w.frame_count > frames and hider.hidden and w.audio.running
                mouse_move(x, y + 30)
                assert wait_until(lambda: not hider.hidden, 500)
                assert wait_until(lambda: hider.hidden, 3600)
                key('escape')
                assert wait_until(lambda: not hider.hidden and not (window.is_fullscreen if popout else w.immersive), 2000)
                assert view.cursor().shape() != Qt.CursorShape.BlankCursor
            w.audio.stop()
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
