import _path
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication, QCheckBox, QSlider
from _handcheck import check, finish, on_primary_screen, wait
from phosphor.editor import qt_app as q

q.configure_graphics()
app = QApplication([])
with patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
     patch.object(q, 'write_workspace', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
    try:
        with check('f2-05'):
            w.add_object('Cube')
            on_primary_screen(w)
            w.resize(1000, 700)
            w.show()
            w.show_panel(q.PANEL_SCENE)
            w.scene_sections.setCurrentIndex(1)
            panel = w.transform_panel
            group = next(a.menu() for a in panel.add_button.menu().actions()
                         if a.text() == 'Multiply & Topology')
            next(a for a in group.actions() if a.text() == 'Fourier').trigger()
            wait(75)
            box, (harmonics, whole) = panel.editors['Fourier']
            assert box.isVisible()
            assert isinstance(harmonics.slider.slider, QSlider) and harmonics.slider.isVisible()
            assert harmonics.caption.text() == 'Harmonics'
            assert harmonics.fx_button.text() == 'ƒ' and harmonics.fx_button.isVisible()
            assert harmonics.auto_button.text() == '◆' and harmonics.auto_button.isVisible()
            assert isinstance(whole.check, QCheckBox) and whole.check.isVisible()
            assert whole.caption.text() == 'Whole route'
            whole.check.click()
            assert panel.stack[panel.current].params[1].value == 1.
            lines = panel.list.currentItem().toolTip().splitlines()
            assert len(lines) == 5
            assert all(phrase in line for phrase, line in zip(
                ('lowest harmonics', 'Whole route off', 'cutoff', 'Short strokes', 'Harmonics expression'), lines))
            area = w.panels[q.PANEL_SCENE]
            assert w.size().width() == 1000 and w.size().height() == 700
            assert area.horizontalScrollBar().maximum() == 0
    finally:
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
