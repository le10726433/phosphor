import _path
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtWidgets import QApplication
from _handcheck import check, finish
from phosphor.editor import qt_app as q
from phosphor.storage.app_files import read_preferences

q.configure_graphics()
app = QApplication([])


def launch():
    return q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))


def edit_and_quit(**values):
    window = launch()
    try:
        window.remember_recent = True
        window.appearance_edited(dict(q.DEFAULT_PREFERENCES, **values))
        assert window.preferences_save.isActive()
    finally:
        assert window.close(), 'window refused to quit'
        app.processEvents()


with TemporaryDirectory() as folder:
    path = Path(folder) / 'preferences.json'
    with patch.object(q, 'PREFERENCES_PATH', path), \
         patch.object(q, 'read_preferences', lambda: read_preferences(path)), \
         patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
        with check('c1-01'):
            edit_and_quit(graphics_quality='Low')
            saved = json.loads(path.read_text())
            assert saved['graphics_quality'] == 'Low'
            saved['future_test'] = {'value': 1}
            path.write_text(json.dumps(saved))
            edit_and_quit(graphics_quality='Low', beam_intensity=.75)
            saved = json.loads(path.read_text())
            assert saved['future_test'] == {'value': 1}
            assert saved['beam_intensity'] == .75
        with check('c1-02'):
            broken = b'{"graphics_quality": "Low"'
            path.write_bytes(broken)
            window = launch()
            try:
                assert window.preferences == q.DEFAULT_PREFERENCES
                assert path.with_suffix('.json.bad').read_bytes() == broken
            finally:
                window.close()
                app.processEvents()
finish()
