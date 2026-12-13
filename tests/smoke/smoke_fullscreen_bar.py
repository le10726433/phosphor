"""Native full-screen Appearance overlay visibility, editing and layout."""
import _path  # noqa: F401
import os
import sys
from types import SimpleNamespace

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from phosphor.editor import qt_app as q
from phosphor.display.glow_trail import VISUAL_DEFAULTS, VISUAL_RANGES
from phosphor.display.phosphor import PHOSPHOR_CUSTOM

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))


def settle():
    QTest.qWait(1000 if sys.platform == 'darwin' and '--headless' not in sys.argv else 100)


def clock_for(hider, view=None):
    if view is not None:  # Park the real pointer at the top left, away from the bar's hover hold.
        QCursor.setPos(view.mapToGlobal(QPoint(8, 8))); app.processEvents()
    clock = [0.]
    hider.clock = lambda: clock[0]
    hider.position = lambda: QPoint(5, 5)
    hider.retarget()  # Restart the idle time on the injected clock.
    return clock


def check_labels(item):
    # Quick visual parenting and QObject ownership can differ for inline components.
    # Keep every wrapper alive: ids of collected PySide wrappers are reused, which skipped most items.
    seen, kept, labels = set(), [], []
    def visit(obj):
        if id(obj) in seen: return
        seen.add(id(obj)); kept.append(obj)
        if obj.metaObject().indexOfProperty('truncated') >= 0:
            labels.append(obj.property('text'))
            assert not obj.property('truncated'), obj.property('text')
        for child in obj.children(): visit(child)
        if hasattr(obj, 'childItems'):
            for child in obj.childItems(): visit(child)
    visit(item)
    assert 'Afterglow colour' in labels and 'Intensity' in labels, labels


try:
    w.show(); settle()
    w.add_object('Tilting circle'); w.scene.saved = w.scene.document()
    w.set_immersive(True); settle(); w.tick()
    clock = clock_for(w.cursor_hider, w.host.view)
    bar = w.fullscreen_bar
    assert bar.item.isVisible()
    w.cursor_hider.check(); clock[0] += 3.1; w.cursor_hider.check()
    assert w.cursor_hider.hidden and not bar.item.isVisible()
    bar.hovered = True; w.cursor_hider.check()
    clock[0] += 3.1; w.cursor_hider.check()
    assert not w.cursor_hider.hidden and bar.item.isVisible()
    bar.edit('trace_thickness', 2.5)
    assert w.preferences['trace_thickness'] == 2.5
    # The bar's own controls follow the preferences (ranges reach QML as arrays).
    slider = bar.item.findChild(QObject, 'trace_thickness')
    assert slider is not None and abs(slider.property('value') - 2.5) < 1e-9, slider.property('value')
    assert abs(slider.property('to') - VISUAL_RANGES['trace_thickness'][1]) < 1e-9
    assert w.appearance_editor.sliders['trace_thickness'].value == 2.5
    assert w.preferences_save.isActive()
    bar.edit('flash_color', '#123456')
    assert w.preferences['phosphor'] == PHOSPHOR_CUSTOM
    assert w.preferences['phosphor_custom']['flash_color'] == '#123456'
    assert w.appearance_editor.phosphor.currentText() == PHOSPHOR_CUSTOM
    bar.defaults()
    assert w.preferences['trace_thickness'] == VISUAL_DEFAULTS['trace_thickness']
    # Test the overlay's actual parent at a constrained logical size, independent
    # of the native full-screen monitor's resolution, then restore its geometry.
    content = w.main_host.view.contentItem()
    original = content.size()
    content.setWidth(1000); content.setHeight(700); app.processEvents()
    assert bar.item.width() <= 1000 and bar.item.height() < 350
    assert bar.item.x() >= 0 and bar.item.y() >= 0
    check_labels(bar.item)
    content.setWidth(original.width()); content.setHeight(original.height())
    bar.hovered = False
    QTest.keyClick(w.host.view, Qt.Key.Key_Escape); settle()
    assert not w.immersive and not bar.item.isVisible()
    w.pop_out(); settle()
    monitor = w.monitor_window
    w.set_trace_fullscreen(True); settle()
    clock = clock_for(monitor.cursor_hider, monitor.host.view)
    assert monitor.bar.item.isVisible()
    monitor.cursor_hider.check(); clock[0] += 3.1; monitor.cursor_hider.check()
    assert monitor.cursor_hider.hidden and not monitor.bar.item.isVisible()
    w.set_trace_fullscreen(False); settle()
    assert not monitor.bar.item.isVisible()
    w.pop_in()
    print('full-screen bar: visibility, holds, Appearance sync, defaults and layout OK')
finally:
    w.scene.saved = w.scene.document()
    w.shutdown_audio(); w.release_views(); w.close()
    app.processEvents()
