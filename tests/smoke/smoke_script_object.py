"""Script editor, drafts, history, replacement and themes. Native Qt or --headless."""
import _path  # noqa: F401
import os
import sys
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from phosphor.editor import qt_app as q
from phosphor.engine.script_object import TEMPLATES
from phosphor.storage.app_files import scene_from_document
from _screen import check_label_fits

q.os.environ['QSG_RENDER_LOOP'] = 'basic'
q.configure_graphics(); app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.show(); QTest.qWait(100)
panel = w.script_panel; editor = panel.editor


def pace():
    # History merges edits from the same focused widget within 0.4 s (U1's typing rule): act at a person's pace.
    QTest.qWait(450)


def apply():
    pace(); editor.setFocus(); QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(30)


def comment(text):
    editor.setFocus(); cursor = editor.textCursor(); cursor.movePosition(QTextCursor.MoveOperation.Start)
    editor.setTextCursor(cursor); QTest.keyClicks(editor, text)


def template(index):
    pace(); panel.templates.setCurrentIndex(index); panel.templates.activated.emit(index); QTest.qWait(30)


def run():
    w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(0)
    next(a for a in w.add_button.menu().actions() if a.text() == 'Script').trigger()
    QTest.qWait(50)
    assert w.scene.shape.solid == q.SCRIPT_OBJECT and panel.isVisibleTo(w.sidebar)
    assert 'Script' in w.shape_list.item(0).text()
    w.resize(1000, 700); w.set_panel_width(q.PANEL_RANGE[0]); QTest.qWait(60)
    assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
    check_label_fits(panel.findChild(QLabel, 'script_help'), 'Script help', q.PANEL_RANGE[0])

    # Tab is a text edit (four spaces), and remains local to the editor.
    editor.setFocus(); cursor = editor.textCursor(); cursor.movePosition(QTextCursor.MoveOperation.End)
    editor.setTextCursor(cursor); before = editor.toPlainText()
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == before + '    '
    QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert editor.toPlainText() == before

    template(1)
    old_source = w.scene.shape.script.source
    comment('# draft ')
    draft = editor.toPlainText()
    variable = w.scene.shape.script.variables[0]
    pace(); panel.variable_rows[0]['value'].slider.commit(variable.value + 1)
    assert editor.toPlainText() == draft and w.scene.shape.script.source == old_source
    apply()
    assert w.scene.shape.script.source == draft
    panel.detail.setFocus(); w.undo(); QTest.qWait(30)
    assert w.scene.shape.script.source == old_source and editor.toPlainText() == old_source
    panel.detail.setFocus(); w.redo(); QTest.qWait(30)
    assert w.scene.shape.script.source == draft and editor.toPlainText() == draft

    # Invalid typing is undoable in the text editor and cannot reach scene history.
    old_source = w.scene.shape.script.source
    cursor = editor.textCursor(); cursor.movePosition(QTextCursor.MoveOperation.End)
    editor.setTextCursor(cursor); editor.insertPlainText('\nimport os')
    QTest.qWait(280)
    assert panel.error.text() and editor.error_line is not None
    apply()
    assert w.scene.shape.script.source == old_source and panel.error.text()
    editor.setFocus(); QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert editor.toPlainText() == old_source
    comment('# focus '); focus_draft = editor.toPlainText()
    pace(); panel.detail.setFocus(); QTest.qWait(40)
    assert w.scene.shape.script.source == focus_draft

    previous = w.scene.shape.script
    template(2)
    assert (w.scene.shape.script.source, w.scene.shape.script.detail) == (TEMPLATES[1][1], TEMPLATES[1][2])
    assert panel.templates.currentIndex() == 0
    panel.detail.setFocus(); w.undo(); QTest.qWait(30)
    assert w.scene.shape.script == previous and editor.toPlainText() == previous.source
    assert panel.detail.value() == previous.detail
    panel.detail.setFocus(); w.redo(); QTest.qWait(30)
    assert w.scene.shape.script.source == TEMPLATES[1][1]
    assert panel.detail.value() == TEMPLATES[1][2]

    # Identical source on a different object must discard the previous object's invalid draft.
    shared = w.scene.shape.script
    next(a for a in w.add_button.menu().actions() if a.text() == 'Script').trigger()
    w.scene.change('script', shared); w.sync()
    w.shape_list.setCurrentRow(0); QTest.qWait(30)
    editor.setPlainText(shared.source + '\nimport os'); panel.live_check()
    assert panel.error.text()
    w.shape_list.setCurrentRow(1); QTest.qWait(30)
    assert editor.toPlainText() == shared.source and not panel.error.text()
    # The same after a removal shifts another Script with the same text into the selected row.
    w.shape_list.setCurrentRow(0); QTest.qWait(30)
    editor.setPlainText(shared.source + '\nimport os'); panel.live_check()
    pace(); w.shape_action('remove'); QTest.qWait(30)
    assert w.scene.shape.script.source == shared.source
    assert editor.toPlainText() == shared.source and not panel.error.text()
    # A template whose variable is named like an object variable is renamed in the text (on the Window).
    pace(); w.scene_sections.setCurrentIndex(1); w.transform_panel.add_variable(); QTest.qWait(30)
    taken = w.scene.shape.transform_variables[0].name
    w.scene_sections.setCurrentIndex(0); QTest.qWait(30)
    clash = next(i for i, (_, text, _) in enumerate(TEMPLATES, 1) if f'\n{taken} = var' in '\n' + text)
    template(clash)
    assert f'{taken}_2 = var' in w.scene.shape.script.source and editor.toPlainText() == w.scene.shape.script.source
    panel.detail.setFocus(); w.undo(); QTest.qWait(30)  # The template, then the object variable.
    panel.detail.setFocus(); w.undo(); QTest.qWait(30)
    assert not w.scene.shape.transform_variables and w.scene.shape.script.source == shared.source

    # Save through the Window while a valid editor draft is still unapplied.
    saved_draft = shared.source + '\n# saved pending draft'
    editor.setPlainText(saved_draft)
    with TemporaryDirectory() as directory:
        old_path = w.sandbox_scene.path
        path = Path(directory) / 'draft.scene.json'; w.sandbox_scene.path = path
        try:
            assert w.save_scene()
            saved = scene_from_document(json.loads(path.read_text(encoding='utf-8')))[0]
            assert saved.shapes[w.scene.selected].script.source == saved_draft
        finally: w.sandbox_scene.path = old_path

    runtime = "def x(s, t, p): return {'a': 1.0}['b']\ndef y(s, t, p): return s\n"
    editor.setPlainText(runtime); apply()
    assert w.scene.shape.script.source == runtime and not panel.error.text()
    w.tick(); QTest.qWait(400)
    assert 'Line 1:' in panel.status.text() and 'not drawn' in panel.status.text()
    editor.setPlainText(runtime + '# draft\n'); panel.update_report()
    assert editor.error_line is None
    editor.setPlainText(runtime)
    row = w.scene.selected
    pace(); w.replace_objects([row], q.PARAMETRIC_OBJECT); QTest.qWait(30)
    assert w.scene.shape.solid == q.PARAMETRIC_OBJECT
    pace(); w.replace_objects([row], q.SCRIPT_OBJECT); QTest.qWait(30)
    assert w.scene.shape.script.source == runtime and editor.toPlainText() == runtime

    for style in ('Modern', 'Vintage', 'Classic'):
        w.appearance_editor.style_choice.setCurrentText(style); QTest.qWait(40)
        assert w.theme.color('field') in editor.styleSheet()


try:
    run()
except BaseException:
    import traceback
    traceback.print_exc()
    w.release_views()
    sys.stdout.flush(); sys.stderr.flush(); os._exit(1)
w.release_views(); w.hide()
print('Script object smoke passed', flush=True)
os._exit(0)
