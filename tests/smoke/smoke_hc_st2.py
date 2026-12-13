import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait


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
        with check('st2-01'):
            editor = w.appearance_editor
            editor.style_choice.setCurrentText('Classic')
            w.timer.stop()

            def panels():
                images = {}
                for name in (q.PANEL_INPUT, q.PANEL_SCENE, q.PANEL_MIX, q.PANEL_SIGNAL, q.PANEL_APPEARANCE):
                    w.show_panel(name)
                    if name == q.PANEL_APPEARANCE:
                        editor.tabs.setCurrentWidget(editor.style_choice.parentWidget())
                    wait(50)
                    images[name] = w.panels[name].grab().toImage()
                images['toolbar'] = w.app_bar.grab().toImage()
                assert all(not image.isNull() for image in images.values())
                return images

            assert editor.mode_row.isHidden()
            classic = panels()
            classic_sheet = w.styleSheet()
            editor.style_choice.setCurrentText('Modern')
            assert w.theme.style == 'Modern' and w.styleSheet() != classic_sheet
            assert w.composer_panel.timeline.theme is w.theme
            assert not editor.mode_row.isHidden()
            assert [editor.mode_choice.itemText(i) for i in range(editor.mode_choice.count())] == [
                'Dark', 'Light', 'System']
            modern = panels()
            assert all(modern[name] != image for name, image in classic.items())
            editor.style_choice.setCurrentText('Classic')
            assert editor.mode_row.isHidden() and w.styleSheet() == classic_sheet
            restored = panels()
            changed = [name for name, image in classic.items() if restored[name] != image]
            editor.style_choice.setCurrentText('Vintage')
            assert editor.mode_row.isHidden()
            assert not changed, f'Classic changed after the style round trip: {changed}'
    finally:
        close_window(w)

finish()
