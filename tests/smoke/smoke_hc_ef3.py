"""Hand checks for EF3 (the full-screen control bar) with real macOS input, beyond smoke_fullscreen_bar.

ef3-01 real pointer moves show the bar and pointer, 3 s still hide both, a held slider and an open menu keep them;
ef3-02 native drags on Size, Intensity and Glow change the trace while dragging, a preset from the menu, the flash
colour's H/S/V sliders (Custom), Appearance agrees, a new window keeps the values, Defaults resets;
ef3-03 the pop-out's full-screen bar: the colour sliders are Quick items in the full-screen view (no other window);
ef3-07 video exports with the bar shown in the pop-out's full screen and with it hidden decode to equal frames.
Native Mac only (CoreGraphics input, the real idle clock).
"""
import _path  # noqa: F401
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

import _handcheck as h
from _handcheck import EnvironmentSkip, bring_to_front, check, finish, on_primary_screen, to_screen, wait, wait_until
from phosphor.display.glow_trail import VISUAL_DEFAULTS
from phosphor.display.phosphor import PHOSPHOR_CUSTOM
from phosphor.editor import qt_app as q
from phosphor.engine.video_export import find_ffmpeg
from phosphor.storage import app_files

q.configure_graphics()
app = QApplication([])
FFMPEG = find_ffmpeg() or ''


def settle():
    wait(1200)  # The native full-screen transition.


def item(bar, name):
    found = bar.item.findChild(QObject, name)
    assert found is not None, name
    return found


def screen_point(view, quick_item, fx=.5, fy=.5):
    """The screen point at a fraction of a Quick item's box (for CoreGraphics input)."""
    scene = quick_item.mapToScene(QPointF(quick_item.width() * fx, quick_item.height() * fy))
    return to_screen(view, QPoint(round(scene.x()), round(scene.y())))


def descendants(quick_item):
    found = [quick_item]
    for child in quick_item.childItems(): found.extend(descendants(child))
    return found


def open_popups(view):
    """The popups open in a Quick view: Qt Quick Controls show them as items in the view's overlay."""
    return [it for it in descendants(view.contentItem())
            if it.metaObject().className() == 'QQuickPopupItem' and it.isVisible()]


def popup_sliders(view):
    return [it for popup in open_popups(view) for it in descendants(popup)
            if it.metaObject().className().startswith('Slider') and it.isVisible()]


def park(view):
    """The pointer away from the bar (top left of the view)."""
    x, y = to_screen(view, QPoint(30, 30))
    h.mouse_move(x, y)


def slider_handle(view, slider):
    return screen_point(view, slider, max(.05, min(.95, slider.property('visualPosition'))), .5)


def native_slide(view, slider, dx, hold_ms=0):
    """Press a slider's handle, drag it dx points in small steps, optionally hold still while pressed, release.
    Returns (values seen while still pressed, the pointer's end point)."""
    x, y = slider_handle(view, slider)
    h.mouse_move(x, y); h.mouse_down(x, y)
    seen = []
    for k in range(1, 11):
        h._mouse(6, x + dx * k / 10, y); wait(30)
        seen.append(slider.property('value'))
    if hold_ms: wait(hold_ms)
    return seen, (x + dx, y)


def video_export(w, target):
    """The real video export (MKV, x264) through its dialog and the Qt save dialog, as smoke_hc_a1 drives it."""
    from phosphor.editor.video_export import VideoExportDialog
    w.preferences['ffmpeg_path'] = FFMPEG
    QApplication.instance().setAttribute(q.Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    seen = []

    def drive():
        dialog = QApplication.activeModalWidget() or next(
            (widget for widget in QApplication.topLevelWidgets()
             if isinstance(widget, (VideoExportDialog, QFileDialog)) and widget.isVisible()), None)
        if isinstance(dialog, VideoExportDialog):
            seen.append('options')
            dialog.resolution.setCurrentIndex(0); dialog.container.setCurrentIndex(1)
            dialog.encoder.setCurrentIndex(dialog.encoder.findText('Software'))
            dialog.duration.setValue(1.)
            dialog.accept()
        elif isinstance(dialog, QFileDialog):
            if 'save' not in seen:
                seen.append('save')
                dialog.setDirectory(str(target.parent))
                dialog.findChild(QLineEdit, 'fileNameEdit').setText(target.name)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
        elif dialog is not None:
            seen.append(dialog.windowTitle()); dialog.reject()

    timer = QTimer(w); timer.timeout.connect(drive); timer.start(25)
    try:
        w.export_video()
    finally:
        timer.stop()
    assert seen == ['options', 'save'], seen
    assert wait_until(lambda: not w.exporting, 60000), 'video export timed out'
    assert target.is_file(), w.status.text()


def frames(path):
    raw = subprocess.run([FFMPEG, '-v', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                         check=True, capture_output=True).stdout
    size = 1080 * 1080 * 3
    return np.frombuffer(raw, np.uint8)[:len(raw) // size * size].reshape(-1, 1080, 1080, 3)


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    preferences = root / 'preferences.json'
    with patch.object(q, 'write_workspace', lambda *args: None), \
            patch.object(q.Window, 'remember_file', lambda *args: None), \
            patch.object(q, 'read_preferences', lambda: app_files.read_preferences(preferences)), \
            patch.object(app_files, 'PREFERENCES_PATH', preferences), patch.object(q, 'PREFERENCES_PATH', preferences):
        w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
        w.remember_workspace = w.remember_recent = False
        try:
            on_primary_screen(w)
            w.resize(1100, 760); w.show(); wait(200)
            bring_to_front(w)
            w.add_object('Tilting circle'); w.scene.saved = w.scene.document()
            w.set_immersive(True); settle()
            view, bar, hider = w.host.view, w.fullscreen_bar, w.cursor_hider

            with check('ef3-01'):
                park(view); wait(100)
                x, y = to_screen(view, QPoint(view.width() // 2, view.height() // 3))
                h.mouse_move(x, y)
                assert wait_until(lambda: bar.item.isVisible() and not hider.hidden, 1000), 'a move must show both'
                park(view)
                assert wait_until(lambda: hider.hidden and not bar.item.isVisible(), 4500), 'still for 3 s: both hide'
                h.mouse_move(x + 20, y + 10)
                assert wait_until(lambda: bar.item.isVisible() and not hider.hidden, 1000), 'a move brings both back'
                # A slider pressed and held still past the idle time keeps the bar (a slow drag).
                glow = item(bar, 'glow_intensity')
                _, (ex, ey) = native_slide(view, glow, 30, hold_ms=3600)
                held_by_drag = bar.item.isVisible() and not hider.hidden
                h.mouse_up(ex, ey); wait(100)
                assert held_by_drag, 'a held slider must keep the bar'
                # An open menu, the pointer still, past the idle time.
                combo = item(bar, 'phosphor')
                cx, cy = screen_point(view, combo)
                h.mouse_move(cx, cy); h.click(cx, cy)
                assert wait_until(lambda: open_popups(view) and bar.pressed, 1500), 'the Preset menu opens'
                wait(3600)
                held_by_menu = bar.item.isVisible() and not hider.hidden
                h.key(h.KEYCODES['return']); wait(300)  # Closes the menu on its current preset.
                assert held_by_menu, 'an open menu must keep the bar'
                assert not open_popups(view) and w.immersive and not bar.pressed, (len(open_popups(view)), w.immersive)
                # Observation for the report (the item does not ask it): Escape with the menu open.
                h.click(cx, cy)
                assert wait_until(lambda: open_popups(view), 1500)
                h.key(h.KEYCODES['escape']); settle()
                print(f'ef3-01 observation: Escape with the Preset menu open closes it '
                      f'{"and also leaves Trace only" if not w.immersive else "and Trace only stays"}', flush=True)
                if w.immersive:
                    h.key(h.KEYCODES['escape']); settle()
                assert not w.immersive and not bar.item.isVisible(), 'Escape leaves Trace only'

            with check('ef3-02'):
                w.set_immersive(True); settle()
                view = w.host.view
                h.mouse_move(*to_screen(view, QPoint(view.width() // 2, view.height() // 3)))
                assert wait_until(lambda: bar.item.isVisible(), 1000)
                follows = {}
                for name, dx in (('trace_thickness', 40), ('beam_intensity', -40), ('glow_intensity', 40)):
                    before = w.preferences[name]
                    slider = item(bar, name)
                    seen, end = native_slide(view, slider, dx)
                    during = w.preferences[name]
                    h.mouse_up(*end); wait(80)
                    follows[name] = (before, during, len(set(seen)))
                    assert during != before and len(set(seen)) >= 3, (name, before, during, seen)
                print(f'ef3-02 live while dragging (before, during, distinct values): {follows}', flush=True)
                # A preset from the menu with the keyboard.
                combo = item(bar, 'phosphor')
                h.click(*screen_point(view, combo))
                assert wait_until(lambda: open_popups(view), 1500)
                preset = w.preferences['phosphor']
                h.key(h.KEYCODES['down']); h.key(h.KEYCODES['return']); wait(200)
                assert w.preferences['phosphor'] != preset, (preset, w.preferences['phosphor'])
                assert w.preferences['phosphor'] != PHOSPHOR_CUSTOM
                # The flash colour's swatch: the H slider in its popup.
                swatch = item(bar, 'flash_color')
                h.click(*screen_point(view, swatch)); wait(400)
                sliders = popup_sliders(view)
                assert len(sliders) == 3, 'the colour popup opens with H, S and V'
                hue = min(sliders, key=lambda s: s.mapToScene(QPointF(0, 0)).y())
                colour = w.preferences['phosphor_custom'].get('flash_color') if w.preferences.get('phosphor_custom') else None
                _, end = native_slide(view, hue, 50)
                h.mouse_up(*end); wait(150)
                h.key(h.KEYCODES['escape']); wait(200)
                assert w.preferences['phosphor'] == PHOSPHOR_CUSTOM, w.preferences['phosphor']
                assert w.preferences['phosphor_custom']['flash_color'] != colour
                wanted = {name: w.preferences[name] for name in ('trace_thickness', 'beam_intensity', 'glow_intensity')}
                wanted_flash = w.preferences['phosphor_custom']['flash_color']
                h.key(h.KEYCODES['escape']); settle()
                assert not w.immersive
                editor = w.appearance_editor
                assert all(abs(editor.sliders[name].value - value) < 1e-6 for name, value in wanted.items()), \
                    ({name: editor.sliders[name].value for name in wanted}, wanted)
                assert editor.phosphor.currentText() == PHOSPHOR_CUSTOM
                w.save_preferences(); wait(300)
                again = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
                try:
                    kept = {name: again.preferences[name] for name in wanted}
                    assert kept == wanted and again.preferences['phosphor'] == PHOSPHOR_CUSTOM \
                        and again.preferences['phosphor_custom']['flash_color'] == wanted_flash, (kept, wanted)
                finally:
                    again.history_timer.stop(); again.timer.stop(); again.force_close = True
                    again.shutdown_audio(); again.release_views(); again.close()
                # Defaults, clicked on the bar.
                w.set_immersive(True); settle()
                view = w.host.view
                h.mouse_move(*to_screen(view, QPoint(view.width() // 2, view.height() // 3)))
                assert wait_until(lambda: bar.item.isVisible(), 1000)
                h.click(*screen_point(view, item(bar, 'bar_defaults'))); wait(200)
                assert all(w.preferences[name] == VISUAL_DEFAULTS[name] for name in wanted), \
                    {name: w.preferences[name] for name in wanted}
                h.key(h.KEYCODES['escape']); settle()

            with check('ef3-03'):
                w.pop_out(); settle()
                monitor = w.monitor_window
                w.set_trace_fullscreen(True); settle()
                mview, mbar = monitor.host.view, monitor.bar
                h.mouse_move(*to_screen(mview, QPoint(mview.width() // 2, mview.height() // 3)))
                assert wait_until(lambda: mbar.item.isVisible(), 1500), 'the pop-out bar shows'
                windows = set(QGuiApplication.topLevelWindows())
                h.click(*screen_point(mview, item(mbar, 'flash_color'))); wait(400)
                sliders = popup_sliders(mview)
                assert len(sliders) == 3 and all(s.window() is mview for s in sliders), \
                    [s.window() for s in sliders]
                # And they work there: the H slider changes the flash colour.
                before = w.preferences.get('phosphor_custom', {}).get('flash_color')
                hue = min(sliders, key=lambda s: s.mapToScene(QPointF(0, 0)).y())
                _, end = native_slide(mview, hue, 40)
                h.mouse_up(*end); wait(150)
                assert w.preferences['phosphor_custom']['flash_color'] != before
                new = [win for win in QGuiApplication.topLevelWindows() if win not in windows and win.isVisible()]
                assert not new, [win.title() for win in new]
                h.key(h.KEYCODES['escape']); wait(200)
                w.set_trace_fullscreen(False); settle()
                w.pop_in(); settle()

            with check('ef3-07'):
                if not FFMPEG: raise EnvironmentSkip('ffmpeg is not installed on this machine')
                w.pop_out(); settle()
                monitor = w.monitor_window
                w.set_trace_fullscreen(True); settle()
                mview, mbar = monitor.host.view, monitor.bar
                h.mouse_move(*to_screen(mview, QPoint(mview.width() // 2, mview.height() // 3)))
                assert wait_until(lambda: mbar.item.isVisible(), 1500)
                mbar.hovered = True  # Kept shown through the export (as a hand resting on the bar).
                shown = root / 'bar-shown.mkv'
                video_export(w, shown)
                was_shown = mbar.item.isVisible()
                mbar.hovered = False
                w.set_trace_fullscreen(False); settle()
                assert not mbar.item.isVisible()
                hidden = root / 'bar-hidden.mkv'
                video_export(w, hidden)
                w.pop_in(); settle()
                a, b = frames(shown), frames(hidden)
                assert was_shown and len(a) == len(b) and len(a) >= 20, (was_shown, len(a), len(b))
                difference = int(np.abs(a.astype(int) - b.astype(int)).max())
                print(f'ef3-07 {len(a)} frames, max pixel difference {difference}', flush=True)
                assert difference == 0, difference
        finally:
            w.history_timer.stop(); w.timer.stop(); w.force_close = True
            w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
