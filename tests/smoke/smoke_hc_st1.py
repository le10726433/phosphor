import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QLabel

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
        with check('st1-01'):
            w.apply_preferences(dict(w.preferences, style='Classic'))
            w.show_panel(q.PANEL_APPEARANCE)
            w.show_preferences()
            editors = {'side panel': w.appearance_editor,
                       'Preferences': w.preferences_dialog.findChild(q.AppearanceEditor)}
            alignment = {}
            for name, editor in editors.items():
                style, rate = editor.style_choice, editor.display_rate
                page = style.parentWidget()
                editor.tabs.setCurrentWidget(page)
                wait(50)
                assert page.layout().itemAt(0).layout().itemAt(1).widget() is style
                assert style.currentText() == 'Classic'
                alignment[name] = style.mapTo(page, QPoint()).x() - rate.mapTo(page, QPoint()).x()
                labels = {label.text(): label for label in page.findChildren(QLabel)}
                assert labels['Style'].x() == labels['Display rate'].x()
            w.preferences_dialog.close()
            assert all(abs(offset) <= 2 for offset in alignment.values()), f'Style box x offsets: {alignment}'
    finally:
        close_window(w)

finish()
