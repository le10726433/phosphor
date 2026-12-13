import _path  # noqa: F401
from io import BytesIO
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
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor.update_dialog import after_start
from phosphor.storage import app_update

q.configure_graphics()
app = QApplication([])
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        action = next(a for a in w.help_menu.actions() if a.text() == 'Check for updates…')
        w.audio.device = SimulatedDevice(48000)
        messages = []
        w.warn = lambda *args: messages.append(args)
        w.error = lambda *args: messages.append(args)
        original_flash = w.flash

        def flash(message):
            if 'updat' in message.casefold():
                messages.append(message)
            original_flash(message)

        w.flash = flash

        with check('up1-01'):
            checks, requests, dialogs = [], [], []
            original = w.check_for_updates

            def checked():
                checks.append(True)
                original()

            def dialog_driver(dialog):
                dialogs.append(dialog.windowTitle())
                dialog.show()
                assert wait_until(lambda: dialog.state != 'checking', 3000)
                dialog.reject()
                return dialog.result()

            # QAction captured the original bound method during Window construction.
            # Observe that path too through the dialog callback and release-fetch hook.
            w.check_for_updates = checked
            w.run_dialog = dialog_driver

            def blocked_request(*args, **kwargs):
                requests.append((args, kwargs))
                raise OSError('Update request intercepted by idle smoke')

            with patch.object(app_update, 'open_url', blocked_request):
                after_start(w, state_dir=Path(folder) / 'updates')
                wait(60000)
                w.add_object('Cube')
                w.play()
                assert wait_until(lambda: w.audio.running, 3000)
                wait(500)
                w.audio.stop()
                assert not (checks or requests or dialogs or messages)
                action.trigger()
                assert len(dialogs) == len(requests) == 1

        with check('up1-02'):
            if os.environ.get('PHOSPHOR_UPDATE_URL'):
                raise AssertionError('Real release check requires the default GitHub URL')
            results = []
            urls = []
            open_url = app_update.open_url

            def observe_url(url):
                urls.append(url)
                return open_url(url)

            def release_dialog(dialog):
                dialog.show()
                try:
                    assert wait_until(lambda: dialog.state != 'checking', 25000)
                    release = dialog.result_data.release if dialog.result_data is not None else None
                    results.append((dialog.state, dialog.status.text(), release))
                finally:
                    dialog.reject()
                return dialog.result()

            w.run_dialog = release_dialog
            with patch.object(app_update, 'open_url', observe_url):
                action.trigger()
            assert urls == [app_update.RELEASES_URL], urls
            assert len(results) == 1 and results[0][0] == 'up_to_date', results
            assert 'is up to date' in results[0][1] and results[0][2] is not None, results

        with check('up1-06'):
            requests = []
            results = []

            def fake_release(url):
                requests.append(url)
                return BytesIO(b'[{"tag_name":"v99.98.97","assets":[]}]')

            def source_dialog(dialog):
                dialog.show()
                try:
                    assert wait_until(lambda: dialog.state != 'checking', 3000)
                    results.append((dialog.kind, dialog.state, dialog.status.text(), dialog.download_dir))
                finally:
                    dialog.reject()
                return dialog.result()

            w.run_dialog = source_dialog
            with patch.object(app_update, 'open_url', fake_release):
                action.trigger()
            assert len(requests) == len(results) == 1
            kind, state, message, download_dir = results[0]
            assert kind == state == 'source'
            assert '99.98.97' in message and 'git pull' in message and download_dir is None, results
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
