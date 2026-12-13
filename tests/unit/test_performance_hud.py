"""View › Performance HUD (UI3): the tool window, its 200 ms updates and both open paths (Qt)."""
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class PerformanceHudWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from phosphor.editor.qt_app import Window
        self.w = Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
        self.w.timer.stop()
        self.w.show(); self.app.processEvents()

    def tearDown(self):
        self.w.force_close = True
        self.w.shutdown_audio()
        self.w.scene.mark_saved(); self.w.project_dirty = False
        self.w.release_views(); self.w.close(); self.w.deleteLater(); self.app.processEvents()
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete); self.w = None

    def open_hud(self):
        self.w.performance_action.setChecked(True)
        self.app.processEvents()
        return self.w.performance_hud

    def test_action_opens_hud_and_housekeeping_reads_underruns(self):
        self.assertIsNone(self.w.performance_hud)
        hud = self.open_hud()
        self.assertIsNotNone(hud)
        self.assertTrue(hud.isVisible())
        self.assertTrue(self.w.performance_action.isChecked())
        self.w.audio.underruns = 7
        self.w.last_status = 0  # Force the 200 ms status block on this call.
        self.w.housekeeping()
        self.assertEqual(hud.values['Underruns'].text(), '7')
        self.assertIn('Hidden-line misses', hud.values)
        self.assertEqual(hud.values['Hidden-line misses'].text(), '0')

    def test_closing_unchecks_action_and_fps_label_reopens(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        hud = self.open_hud()
        hud.close(); self.app.processEvents()
        self.assertFalse(hud.isVisible())
        self.assertFalse(self.w.performance_action.isChecked())
        QTest.mouseClick(self.w.backend_label, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.w.performance_action.isChecked())
        self.assertTrue(hud.isVisible())

    def test_label_keeps_its_hint_and_only_the_left_button_toggles(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        self.w.last_status = 0; self.w.housekeeping()  # Rewrites the fps text and its tooltip.
        self.assertIn('Click for the Performance HUD', self.w.backend_label.toolTip())
        QTest.mouseClick(self.w.backend_label, Qt.MouseButton.RightButton)
        self.assertIsNone(self.w.performance_hud)
        QTest.mouseClick(self.w.backend_label, Qt.MouseButton.LeftButton); self.app.processEvents()
        hud = self.w.performance_hud
        self.assertTrue(hud.isVisible())
        QTest.mouseClick(self.w.backend_label, Qt.MouseButton.LeftButton); self.app.processEvents()
        self.assertFalse(hud.isVisible()); self.assertFalse(self.w.performance_action.isChecked())
        self.w.performance_action.setChecked(True); self.app.processEvents()
        self.w.release_views(); self.app.processEvents()
        self.assertFalse(hud.isVisible()); self.assertFalse(self.w.performance_action.isChecked())


if __name__ == '__main__':
    unittest.main()
