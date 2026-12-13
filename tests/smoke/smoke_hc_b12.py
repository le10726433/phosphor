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
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolButton
from _handcheck import bring_to_front, key
from phosphor.editor.composer_view import CLIP_TEMPLATES

q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        with check('b12-03'):
            w.set_workspace(q.COMPOSER)
            w.resize(1920, 850)
            wait(150)
            panel = w.composer_panel
            button = panel.add_clip
            assert panel.add_clip_template is button
            assert button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup
            assert not panel.clip_row_wrapped, panel.width()
            assert panel.transport_row.indexOf(panel.clip_controls) >= 0
            clips = len(w.project.clips)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=QPoint(8, button.height() // 2))
            assert len(w.project.clips) == clips + 1
            opened = []
            menu = button.menu()

            def inspect():
                opened.extend(a.text() for a in menu.actions())
                QTimer.singleShot(0, menu.hide)

            menu.aboutToShow.connect(inspect)
            QTimer.singleShot(1000, menu.hide)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton,
                             pos=QPoint(button.width() - 4, button.height() // 2))
            expected = [label for label, _ in CLIP_TEMPLATES[0][1]]
            expected.extend(heading for heading, _ in CLIP_TEMPLATES[1:])
            assert [label for label in opened if label] == expected, opened
            assert len(w.project.clips) == clips + 1

        with check('b12-04'):
            import phosphor.editor.shortcuts as shortcuts

            assert all('Command+Shift+3' not in entry.macos and 'Shift+Command+3' not in entry.macos
                       for entry in shortcuts.SHORTCUTS)
            if QGuiApplication.platformName() != 'cocoa':
                raise SkipTest('needs native CoreGraphics shortcuts')
            screenshot = QKeySequence('Ctrl+Shift+3')
            assert all(screenshot not in action.shortcuts() for action in w.findChildren(q.QAction))
            errors = []
            w.error = lambda error: errors.append(str(error))
            bring_to_front(w)
            key('3', 'control+cmd')
            assert w.desk3d, errors
            key('3', 'control+cmd')
            assert not w.desk3d
            opened = []
            w.run_dialog = lambda dialog: opened.append(type(dialog).__name__) or 0
            key('k', 'cmd')
            assert opened == ['QuickAddDialog'], opened

        with check('b12-05'):
            appearance = w.appearance_editor
            w.apply_preferences(dict(w.preferences, graphics_quality='High', show_grid=True,
                                     grid_style='Graticule', crt_glow=True, glow_size=17,
                                     glass_vignette=.37, beam_profile='Gaussian',
                                     phosphor=q.DEFAULT_PREFERENCES['phosphor']))
            controls = (appearance.sliders['glass_vignette'], appearance.glow,
                        appearance.grid_style, appearance.beam_profile,
                        appearance.sliders['glow_size'], appearance.sliders['glow_intensity'])
            keys = ('glass_vignette', 'crt_glow', 'grid_style', 'beam_profile', 'glow_size', 'glow_intensity')
            saved = {name: appearance.values()[name] for name in keys}
            assert all(control.isEnabled() for control in controls)
            appearance.graphics_quality.setCurrentText('Low')
            assert all(not control.isEnabled() and control.toolTip() for control in controls)
            appearance.graphics_quality.setCurrentText('High')
            assert all(control.isEnabled() for control in controls)
            assert {name: appearance.values()[name] for name in keys} == saved
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
