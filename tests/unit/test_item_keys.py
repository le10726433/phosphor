"""Offscreen regressions for item activation and the Display form layout."""
import os
import unittest
from unittest.mock import patch

from phosphor.editor.browser_panel import FILE, KIND, PATH, FileList, LibraryPage
from phosphor.editor.item_keys import activate_current, is_activate_key
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QSizePolicy, QWidget


class ItemKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def test_current_file_activates_once_for_return_and_keypad_enter(self):
        view = FileList()
        for name in ('one.wav', 'two.wav'):
            item = QListWidgetItem(name, view)
            item.setData(PATH, '/tmp/' + name); item.setData(KIND, FILE)
        view.setCurrentRow(1)
        activated = []
        view.itemActivated.connect(activated.append)
        for key, modifiers in ((Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
                               (Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)):
            activated.clear()
            QTest.keyClick(view, key, modifiers)
            self.assertEqual(activated, [view.item(1)])
        activated.clear()
        QTest.keyClick(view, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(activated, [])
        view.setCurrentRow(-1)
        QTest.keyClick(view, Qt.Key.Key_Return)
        self.assertEqual(activated, [])

    def test_library_callback_and_wrapping_hint(self):
        activated = []
        page = LibraryPage('A long transforms caption', 'Add', activated.append)
        page.set_entries([('One', '', 'first'), ('Two', '', 'second')])
        page.list.setCurrentRow(1)
        QTest.keyClick(page.list, Qt.Key.Key_Return)
        self.assertEqual(activated, ['second'])
        self.assertTrue(page.hint.sizePolicy().hasHeightForWidth())
        self.assertEqual(page.hint.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored)
        self.assertEqual(page.hint.minimumWidth(), 0)

    def test_helper_on_plain_results_list(self):
        # Exercise the shared manual-results activation without loading the manual.
        view = QListWidget(); view.addItems(['First result', 'Second result']); view.setCurrentRow(1)
        opened = []
        view.itemActivated.connect(opened.append)
        for key, modifiers in ((Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
                               (Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)):
            event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers)
            self.assertTrue(is_activate_key(event))
            self.assertTrue(activate_current(view))
        self.assertEqual(opened, [view.item(1), view.item(1)])
        for modifier in (Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier,
                         Qt.KeyboardModifier.AltModifier, Qt.KeyboardModifier.MetaModifier):
            self.assertFalse(is_activate_key(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, modifier)))
        self.assertFalse(is_activate_key(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)))
        view.setCurrentRow(-1)
        self.assertFalse(activate_current(view))

    def test_display_form_columns_and_hidden_mode_row(self):
        from phosphor.display import theme as themes
        from phosphor.editor.preference_panels import AppearanceEditor
        from phosphor.editor.qt_app import SliderInput
        from phosphor.storage.app_files import DEFAULT_PREFERENCES

        editor = AppearanceEditor(SliderInput, dict(DEFAULT_PREFERENCES))
        self.addCleanup(editor.close)
        editor.resize(400, 650); editor.show_mode(themes.MODERN); editor.show(); self.app.processEvents()
        form = editor.display_form
        self.assertTrue(form.isRowVisible(editor.mode_row_index))
        self.assertEqual(len({combo.x() for combo in (editor.style_choice, editor.mode_choice,
                                                    editor.display_rate, editor.graphics_quality)}), 1)
        old_y = editor.display_rate.y()
        editor.show_mode(themes.CLASSIC); self.app.processEvents()
        self.assertFalse(form.isRowVisible(editor.mode_row_index))
        self.assertTrue(editor.mode_choice.isHidden())
        self.assertLess(editor.display_rate.y(), old_y)


if __name__ == '__main__':
    unittest.main()
