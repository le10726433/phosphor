"""Native Escape ordering for the Appearance bar in every full-screen view."""
import _path  # noqa: F401
import sys
from types import SimpleNamespace

from PySide6.QtCore import QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from phosphor.editor import qt_app as q

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))


def settle():
    QTest.qWait(1000 if sys.platform == 'darwin' else 150)


def hold(hider, view, bar):
    QCursor.setPos(view.mapToGlobal(QPoint(8, 8))); app.processEvents()
    hider.clock = lambda: 0.
    hider.position = lambda: QPoint(5, 5)
    hider.retarget()
    bar.hovered = True
    hider.check()
    settle()
    assert bar.item.isVisible()


def control(bar, name):
    item = bar.item.findChild(QObject, name)
    assert item is not None, name
    return item


def click(view, item):
    centre = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     centre.toPoint())
    settle()


def escape(view):
    QTest.keyClick(view, Qt.Key.Key_Escape)
    settle()


try:
    w.show(); settle()
    w.add_object('Tilting circle'); w.scene.saved = w.scene.document()
    # Fix the appearance values used by the controls under test.
    w.fullscreen_bar.edit('phosphor', w.fullscreen_bar.state['choices']['phosphor'][0])
    w.fullscreen_bar.edit('trace_interpolation', 'Off')
    w.fullscreen_bar.edit('flash_color', '#123456')
    for mode in ('trace', 'window', 'monitor'):
        if mode == 'monitor':
            w.pop_out(); settle()
            monitor = w.monitor_window
            view, bar, hider = monitor.host.view, monitor.bar, monitor.cursor_hider
            enter = lambda: w.set_trace_fullscreen(True)
            active = lambda: monitor.is_fullscreen
        else:
            view, bar, hider = w.main_host.view, w.fullscreen_bar, w.cursor_hider
            if mode == 'trace':
                enter = lambda: w.set_immersive(True)
                active = lambda: w.immersive
            else:
                enter = lambda: w.set_fullscreen(True)
                active = lambda: w.isFullScreen()
        assert not bar.item.isVisible() and bar.close_popup() is False, mode
        if mode == 'window':
            # Plain Full screen has no bar (manual 10.5): Escape leaves at once, as before.
            enter(); settle(); w.tick()
            assert active() and not bar.item.isVisible() and bar.close_popup() is False
            QTest.keyClick(view, Qt.Key.Key_Escape); settle()
            assert not active(), mode
            continue
        for popup in ('preset', 'more', 'colour', 'none'):
            enter(); settle(); w.tick()
            hold(hider, view, bar)
            assert active(), (mode, popup)
            assert bar.close_popup() is False
            if popup == 'preset':
                combo = control(bar, 'phosphor')
                click(view, combo)
                # A ComboBox's popup can't reach Python (no converter): the bar's own count of open popups tells.
                assert bar.item.property('popups') == 1 and bar.pressed
                escape(view)
                assert bar.item.property('popups') == 0 and active(), mode
            elif popup == 'more':
                click(view, control(bar, 'bar_more'))
                more = control(bar, 'bar_more_popup')
                assert more.property('visible')
                combo = control(bar, 'trace_interpolation')
                click(view, combo)
                assert bar.item.property('popups') == 2
                escape(view)
                assert more.property('visible') and active(), mode
                assert bar.pressed and bar.item.property('popups') == 1
                escape(view)
                assert not more.property('visible') and active(), mode
            elif popup == 'colour':
                click(view, control(bar, 'flash_color'))
                colour = control(bar, 'bar_colour_popup')
                assert colour.property('visible') and bar.pressed
                escape(view)
                assert not colour.property('visible') and active(), mode
            assert bar.item.property('popups') == 0 and not bar.pressed
            escape(view)
            assert not active() and not bar.item.isVisible(), (mode, popup)
            assert bar.close_popup() is False
        if mode == 'monitor':
            w.pop_in(); settle()
    print('bar Escape: preset, nested More, colour and no popup in Trace only and the full-screen trace; plain Full screen OK')
finally:
    w.scene.saved = w.scene.document()
    w.shutdown_audio(); w.release_views(); w.close()
    app.processEvents()
