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
import numpy as np
from PySide6.QtGui import QImage, QGuiApplication
from PySide6.QtQuick import QSGRendererInterface

q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        with check('bs2-04'):
            if QGuiApplication.platformName() != 'cocoa':
                raise SkipTest('needs native Metal bench rendering')
            errors = []
            w.error = lambda error: errors.append(str(error))
            w.set_desk3d(True)
            assert w.desk3d, errors
            host = w.desk3d_host
            for tier in ('Low', 'Medium', 'High', 'Ultra'):
                swaps = []
                callback = lambda: swaps.append(True)
                host.view.frameSwapped.connect(callback)
                try:
                    w.appearance_editor.graphics_quality.setCurrentText(tier)
                    assert w.preferences['graphics_quality'] == tier
                    for count in (1, 2, 3):
                        host.view.update()
                        assert wait_until(lambda: len(swaps) >= count, 5000), tier
                finally:
                    host.view.frameSwapped.disconnect(callback)
                assert host.view.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Metal
                grab = host.view.grabWindow().convertToFormat(QImage.Format.Format_RGBA8888)
                assert not grab.isNull(), tier
                pixels = np.frombuffer(grab.bits(), dtype=np.uint8).reshape(-1, 4)
                assert np.count_nonzero(pixels[:, :3] > 16) > len(pixels) // 100, tier
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
