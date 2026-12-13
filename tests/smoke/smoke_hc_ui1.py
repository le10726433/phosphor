import _path  # noqa: F401

from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait, wait_until
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    os.environ['PHOSPHOR_USER_DIR'] = folder
    from phosphor.editor import qt_app as q

    q.configure_graphics()
    app = QApplication([])

    def open_window(workspace='Sandbox'):
        window = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
        window.resize(1100, 760)
        window.show()
        wait(70)
        return window

    def close_window(window):
        window.history_timer.stop()
        window.timer.stop()
        window.shutdown_audio()
        window.force_close = True
        window.close()
        wait(30)

    w = open_window()
    try:
        with check('ui1-01'):
            from phosphor.audio.simulated_output import SimulatedDevice

            w.handles_seen = 100.
            start = w.handles_seen + q.HANDLE_HOLD
            alphas = [w.handle_opacity(start + offset) for offset in (.01, .06, .12)]
            assert 1 > alphas[0] > alphas[1] > alphas[2] > 0, alphas
            assert 1.35 <= q.HANDLE_HOLD <= 1.65
            w.add_object('Cube')
            w.add_object('Tilting circle')
            w.audio.device = SimulatedDevice(48000)
            w.reveal_handles()
            assert w.handle_opacity() == 1.
            try:
                w.play_button.click()
                assert wait_until(lambda: w.audio.running and w.handle_opacity() == 0., 3000)
                wait(200)
                assert w.audio.running and w.handle_opacity() == 0. and not len(w.host.scope.overlays[-1][0])
            finally:
                w.audio.stop()

        with check('ui1-05'):
            manual = w.open_manual()
            wait(80)
            view = manual.view
            view.search_field.setText('phosphor')
            QTest.keyClick(view.search_field, Qt.Key.Key_Return)
            first = view.browser.textCursor().selectionStart()
            assert view.browser.textCursor().hasSelection()
            QTest.keyClick(view.search_field, Qt.Key.Key_Return)
            assert view.browser.textCursor().selectionStart() != first
            QTest.keyClick(view.search_field, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
            assert view.browser.textCursor().selectionStart() == first
            w.activateWindow()
            QTest.mouseClick(w.bar_buttons[q.PANEL_SCENE], Qt.MouseButton.LeftButton)
            before = len(w.scene.settings.shapes)
            w.add_object('Cube')
            wait(80)
            assert len(w.scene.settings.shapes) == before + 1
            assert manual.isVisible() and manual.windowHandle().transientParent() is w.windowHandle()
            area = manual.screen().availableGeometry()
            manual.setGeometry(area.x() + 40, area.y() + 40,
                               min(540, area.width() - 70), min(440, area.height() - 70))
            wait(700)
            manual.close()
            expected = tuple(w.preferences['manual_geometry'])
            w.save_preferences()
            close_window(w)
            w = open_window()
            reopened = w.open_manual()
            wait(100)
            assert all(abs(x - y) <= 4 for x, y in zip(reopened.placed(), expected)), (reopened.placed(), expected)
            reopened.close()

        with check('ui1-07'):
            close_window(w)
            w = open_window('Composer')
            view = w.composer_panel.timeline
            view.set_roll_option('roll_velocity_lane', True)
            w.apply_preferences(dict(w.preferences, roll_velocity_collapsed=False))
            menu = view.build_velocity_menu()
            next(a for a in menu.actions() if a.objectName() == 'collapse_velocity_lane').trigger()
            assert view.roll_velocity_collapsed
            w.save_preferences()
            close_window(w)
            w = open_window('Composer')
            assert w.composer_panel.timeline.roll_velocity_collapsed

        with check('ui1-08'):
            from PySide6.QtCore import QPoint
            from phosphor.editor import composer_view as cv
            from phosphor.engine.composition import Clip
            from phosphor.engine.signal_engine import Shape

            settings = replace(w.project.clips[0].settings, shapes=(Shape(),))
            lanes = (('gain', ((0., .5, 'linear'), (2., 1., 'linear'))),)
            clip = Clip(0., 4., settings, name='A', lanes=lanes)
            other = Clip(6., 8., w.project.clips[0].settings, name='B')
            w.load_project(replace(w.project, clips=(clip, other)), None)
            view = w.composer_panel.timeline
            view.scroll, view.scale = 0., 40.
            y = cv.RULER + cv.TRACK // 2
            start, stop = (QPoint(round(view.x_of(beat)), y) for beat in (2., 10.))
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(view, stop, 20)
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=stop)
            w.commit_history()
            assert w.project.clips == (replace(other, start=0.), replace(clip, start=10.))
            assert w.history._index == 1 and w.undo_action.text() == 'Undo Move clip'
            w.undo()
            assert w.project.clips == (clip, other)
    finally:
        close_window(w)

finish()
