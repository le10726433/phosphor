"""Interrupted slider drags must commit and stop holding history open."""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout, QWidget
from shiboken6 import delete

from phosphor.editor import qt_app


class SliderDragReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.input = qt_app.SliderInput(0.5)
        QVBoxLayout(self.parent).addWidget(self.input)
        self.parent.show()
        self.app.processEvents()
        self.edits = []
        self.input.edited.connect(self.edits.append)

    def tearDown(self):
        self.parent.hide()
        qt_app.flush_sliders()
        delete(self.parent)

    def start_drag(self):
        self.input.slider.setSliderDown(True)
        self.assertIn(self.input, qt_app._down_sliders)
        self.assertTrue(qt_app.sliders_down())
        self.input.slider.setValue(7500)
        self.assertIn(self.input, qt_app._pending_sliders)

    def assert_released(self):
        self.assertFalse(qt_app.sliders_down())
        self.assertFalse(self.input.slider.isSliderDown())
        self.assertNotIn(self.input, qt_app._down_sliders)
        self.assertEqual(self.edits, [0.75])

    def test_hiding_parent_releases_and_commits(self):
        self.start_drag()
        self.parent.hide()
        # hideEvent itself must commit, without waiting for a history poll.
        self.assertEqual(self.edits, [0.75])
        self.assert_released()

    def test_hidden_slider_is_released_on_poll(self):
        self.parent.hide()
        # Simulate a missed hide event by pressing an already hidden slider.
        self.input.slider.setSliderDown(True)
        self.input.slider.setValue(7500)
        self.assert_released()

    def test_modal_releases_and_commits(self):
        self.start_drag()
        dialog = QDialog(self.parent)
        dialog.setModal(True)
        try:
            dialog.show()
            self.assertIs(QApplication.activeModalWidget(), dialog)
            self.assert_released()
        finally:
            dialog.hide()
            delete(dialog)

    def test_deleted_pending_slider_does_not_abort_flush(self):
        stale = qt_app.SliderInput(0.5)
        qt_app._pending_sliders[stale] = 0.6
        delete(stale)
        self.start_drag()
        qt_app.flush_sliders()
        self.assertEqual(self.edits, [0.75])
        self.assertFalse(qt_app._pending_sliders)


if __name__ == '__main__':
    unittest.main()
