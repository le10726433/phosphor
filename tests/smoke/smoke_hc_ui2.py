import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QPushButton, QScrollArea, QToolTip
from PySide6.QtGui import QHelpEvent
from PySide6.QtCore import QEvent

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
        window.init_shortcuts(root / 'shortcuts.json')
        return window

    def close_window(window):
        window.history_timer.stop()
        window.timer.stop()
        window.shutdown_audio()
        window.force_close = True
        window.close()
        wait(30)

    keys = ('palette', 'grid_divisions', 'crt_scanlines', 'crt_glow')
    old = {key: q.DEFAULT_PREFERENCES[key] for key in keys}
    (root / 'preferences.json').write_text(json.dumps(dict(old, glow_size=8)), encoding='utf-8')
    w = open_window()
    try:
        from phosphor.editor.panel_widgets import InlineCaption
        from phosphor.storage.shortcut_bindings import ShortcutBindings, write_bindings

        with check('ui2-01'):
            w.resize(1000, 700)
            w.add_object(q.PARAMETRIC_OBJECT)
            w.show_panel(q.PANEL_SCENE)
            w.set_panel_width(280)
            wait(60)
            buttons = (w.add_button, w.quick_add_button, w.duplicate_button, w.remove_button)
            assert all(button.isVisible() for button in buttons)
            assert len({button.y() for button in buttons}) > 1
            scene_width = w.shape_list.width()
            font_height = w.add_button.fontMetrics().height()
            w.set_panel_width(550)
            wait(60)
            assert w.shape_list.width() > scene_width and w.add_button.fontMetrics().height() == font_height
            assert len({button.y() for button in buttons}) == 1
            w.set_panel_width(280)
            elided = []
            for panel_id in (q.PANEL_SCENE, q.PANEL_APPEARANCE, q.PANEL_SIGNAL):
                w.show_panel(panel_id)
                if panel_id == q.PANEL_APPEARANCE:
                    tabs = w.appearance_editor.tabs
                    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == 'Decay'))
                wait(70)
                panel = w.panels[panel_id]
                for area in (panel, *panel.findChildren(QScrollArea)):
                    if area.isVisible():
                        assert area.horizontalScrollBar().maximum() == 0, panel_id
                elided.extend(c for c in panel.findChildren(InlineCaption) if c.isVisible() and c.elided())
            if not elided:
                # Exercise the real tooltip path if this font fits every caption at 280 px.
                caption = InlineCaption('A caption too long for the minimum side panel width ' * 3)
                caption.resize(100, caption.sizeHint().height())
                assert caption.elided()
                elided.append(caption)
            for caption in elided:
                pos = caption.rect().center()
                QApplication.sendEvent(caption, QHelpEvent(QEvent.Type.ToolTip, pos, caption.mapToGlobal(pos)))
                assert QToolTip.text().startswith(caption.text())
                QToolTip.hideText()
            w.save_preferences()
            close_window(w)
            w = open_window()
            w.show_panel(q.PANEL_SIGNAL)
            wait(50)
            assert w.preferences['panel_width'] == 280 and abs(w.sidebar.width() - 280) <= 2

        with check('ui2-04'):
            assert w.preferences['glow_size'] == 8
            w.show_panel(q.PANEL_APPEARANCE)
            editor = w.appearance_editor
            tabs = editor.tabs
            tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == 'Beam'))
            entry = editor.sliders['glow_size']
            entry.slider.setValue(entry.slider.maximum())
            assert w.preferences['glow_size'] == 36
            defaults = next(b for b in w.panels[q.PANEL_APPEARANCE].findChildren(QPushButton) if b.text() == 'Defaults')
            defaults.click()
            assert w.preferences['glow_size'] == 12 and editor.values()['glow_size'] == 12

        with check('ui2-03'):
            for panel in (q.PANEL_SCENE, q.PANEL_APPEARANCE):
                w.show_panel(panel)
                tabs = w.scene_sections if panel == q.PANEL_SCENE else w.appearance_editor.tabs
                wait(50)
                bar = tabs.tabBar()
                assert tabs.isVisible() and bar.isVisible()
                assert 0 <= bar.tabRect(0).left() + bar.x() <= 1

        with check('ui2-08'):
            exported = root / 'windows-shortcuts.json'
            windows = ShortcutBindings({'trace_only': ('Ctrl+Alt+T',)}, platform='win32')
            write_bindings(windows, exported)
            w.show_preferences('Controls')
            dialog = w.preferences_dialog
            controls = dialog.findChild(q.QWidget, 'controls_tabs').parentWidget()
            editor = controls.shortcut_editor
            w.pick_shortcuts_file = lambda save: str(exported)
            w.ask = lambda title, message: True
            warnings = []
            w.warn = lambda title, message: warnings.append((title, message))
            editor.import_file()
            assert not warnings and w.shortcut_bindings.keys('trace_only') == ('Ctrl+Alt+T',), warnings
            editor.select('trace_only')
            w.capture_shortcut = lambda description, current: 'Ctrl+Alt+Shift+T'
            editor.change()
            sequence = w.immersive_action.shortcut()
            assert sequence == QKeySequence('Ctrl+Alt+Shift+T')
            view_menu = next(action.menu() for action in w.menuBar().actions() if action.text() == 'View')
            assert w.immersive_action in view_menu.actions()
            w.show_shortcuts()
            table = w.shortcuts_window.table
            displayed = next(table.item(i, 1).text() for i in range(table.rowCount())
                             if table.item(i, 0).text() == 'Trace only')
            assert displayed == sequence.toString(QKeySequence.SequenceFormat.NativeText)
            if sys.platform == 'darwin':
                assert '⌘' in displayed
            w.shortcuts_window.close()
            dialog.reject()

        with check('ui2-09'):
            close_window(w)
            (root / 'shortcuts.json').write_text('{damaged', encoding='utf-8')
            w = open_window()
            assert w.shortcut_error and w.immersive_action.shortcut() == q.default_key_sequences('trace_only')[0]
            assert w.shortcut_error in w.status.text()
            assert (root / 'shortcuts.json').read_text(encoding='utf-8') == '{damaged'
            w.show_preferences('Controls')
            dialog = w.preferences_dialog
            editor = dialog.findChild(q.QWidget, 'controls_tabs').parentWidget().shortcut_editor
            assert 'Reset all' in editor.message.text()
            w.ask = lambda title, message: True
            editor.reset_all()
            assert not w.shortcut_error and not json.loads((root / 'shortcuts.json').read_text())['bindings']
            dialog.reject()
    finally:
        close_window(w)

finish()
