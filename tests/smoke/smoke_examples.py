"""Native check for the example menu and untitled Composer copies."""
import _path  # noqa: F401
import sys
from types import SimpleNamespace

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.storage.examples import examples
from phosphor.storage.project_files import read_project

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.show()
QTest.qWait(100)

try:
    file_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace('&', '') == 'File')
    example_action = next(a for a in file_menu.actions() if a.text() == 'Open example')
    assert example_action.isEnabled()
    assert example_action.menu() is not None
    assert len(example_action.menu().actions()) == 4
    assert [a.text() for a in example_action.menu().actions()] == [title for title, _ in examples()]
    for title, path in examples():
        w.open_example(path, title)
        assert w.workspace == q.COMPOSER
        assert w.project_path is None
        assert len(w.project.clips) == len(read_project(path, []).clips)
finally:
    w.timer.stop(); w.shutdown_audio(); w.force_close = True; w.close(); app.processEvents()

print('examples smoke OK')
sys.exit(0)
