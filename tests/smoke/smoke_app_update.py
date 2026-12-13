"""Drive user-requested updates against a loopback release server, native or --headless."""
import _path  # noqa: F401
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from _screen import exit_cleanly_on_failure
from phosphor.editor import qt_app as q
from phosphor.editor import update_dialog
from phosphor.storage import app_update, app_update_helper
from phosphor.storage.build_info import VERSION

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from fake_release_server import FakeReleases

exit_cleanly_on_failure()
q.configure_graphics()
app = QApplication([])


def wait(dialog):
    deadline = time.monotonic() + 20
    while dialog.state in ('checking', 'downloading', 'unpacking'):
        assert time.monotonic() < deadline, (dialog.state, dialog.status.text())
        QTest.qWait(20)


def expect(dialog, state, *buttons):
    assert dialog.state == state, (dialog.state, dialog.status.text())
    assert {name for name, button in dialog.buttons.items() if button.isVisible()} == set(buttons)


with tempfile.TemporaryDirectory(prefix='phosphor-update-smoke-') as folder, \
        patch.object(q, 'write_workspace', lambda *args: None):
    root = Path(folder)
    server = FakeReleases(root / 'server')
    previous_url = os.environ.get('PHOSPHOR_UPDATE_URL')
    os.environ['PHOSPHOR_UPDATE_URL'] = server.serve()
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    try:
        w.resize(1100, 760); w.show(); QTest.qWait(100)
        actions = w.help_menu.actions()
        action = next(a for a in actions if a.text() == 'Check for updates…')
        assert actions[actions.index(action) - 1].text() == 'Manual'
        counter = [0]

        def run(scenario, kind='windows', prepare=None, drive=None):
            counter[0] += 1
            case = root / str(counter[0]); case.mkdir()
            server.set_scenario(scenario, payload_kind='mac' if kind == 'mac' else 'windows')
            record = dict(urls=[], files=[], launches=[], quits=[], close_states=[])
            def driver(dialog):
                record['dialog'] = dialog
                dialog.kind = kind
                dialog.system = 'darwin' if kind == 'mac' else 'win32'
                dialog.machine = 'arm64' if kind == 'mac' else 'AMD64'
                dialog.current = VERSION
                dialog.state_dir = case / 'state'
                dialog.download_dir = case / 'downloads'
                dialog.app_dir = case / 'phosphor'
                dialog.app_dir.mkdir(); (dialog.app_dir / 'phosphor.exe').write_bytes(b'old exe')
                dialog.open_url = record['urls'].append
                dialog.open_file = record['files'].append
                dialog.launch_helper = lambda *args: record['launches'].append(args)
                dialog.quit_app = lambda: record['quits'].append(True)
                def close():
                    record['close_states'].append(not dialog.isVisible())
                    return True
                dialog.close_app = close
                dialog.ask = lambda *args: True
                dialog.powershell = sys.executable
                if prepare: prepare(dialog)
                dialog.show()
                wait(dialog)
                if drive: drive(dialog, record)
                else: dialog.reject()
                return dialog.result()
            w.run_dialog = driver
            action.trigger()
            assert 'dialog' in record, 'Help action did not open the dialog'
            return record

        def up_to_date(d, r):
            expect(d, 'up_to_date', 'close'); d.buttons['close'].click()
        run('up_to_date', drive=up_to_date)

        def install(d, r):
            expect(d, 'newer', 'install', 'release_page', 'close')
            assert d.notes.isVisible() and 'verified update' in d.notes.toPlainText()
            d.buttons['install'].click(); wait(d)
            expect(d, 'ready', 'restart', 'later')
            assert (app_update.sibling(d.app_dir, '.new') / 'phosphor.exe').is_file()
            d.buttons['restart'].click()
            assert d.install_plan
        success = run('newer', drive=install)
        d = success['dialog']
        assert (d.state_dir / 'pending.json').is_file()
        assert (d.state_dir / app_update_helper.SCRIPT_NAME).is_file()
        assert len(success['launches']) == 1 and success['quits'] == [True]
        assert success['launches'][0][1]['PHOSPHOR_UPDATE_APP_DIR'] == str(d.app_dir)
        assert success['close_states'] == [True], 'App close preceded dialog close'

        refused = run('newer', prepare=lambda d: setattr(d, 'close_app', lambda: False), drive=install)
        d = refused['dialog']
        assert not app_update.sibling(d.app_dir, '.new').exists()
        assert not (d.state_dir / 'pending.json').exists()
        assert not refused['launches'] and not refused['quits']

        def mismatch(d, r):
            d.buttons['install'].click(); wait(d)
            expect(d, 'verify_failed', 'release_page', 'close')
            assert not list(d.download_dir.iterdir())
            assert not app_update.sibling(d.app_dir, '.new').exists()
            d.reject()
        run('mismatch', drive=mismatch)

        def missing(d, r):
            expect(d, 'no_checksums', 'release_page', 'close')
            assert d.buttons['close'].text() == 'Not now'
            d.buttons['release_page'].click()
            assert r['urls'] == [d.result_data.release.page_url]
            assert not d.download_dir.exists()
            d.reject()
        run('missing_checksums', drive=missing)

        def mac(d, r):
            d.buttons['install'].click(); wait(d)
            expect(d, 'mac_open', 'close')
            assert len(r['files']) == 1 and r['files'][0].is_file()
            assert r['files'][0].suffix == '.dmg' and 'right-click' in d.status.text()
            d.reject()
        run('newer', kind='mac', drive=mac)

        def source(d, r):
            expect(d, 'source', 'release_page', 'close')
            assert 'git pull' in d.status.text() and not d.download_dir.exists()
            d.reject()
        run('newer', kind='source', drive=source)

        def cancel(d, r):
            d.buttons['install'].click(); d.buttons['cancel'].click(); wait(d)
            expect(d, 'cancelled', 'install', 'close')
            assert not d.download_dir.exists() or not list(d.download_dir.iterdir())
            assert not app_update.sibling(d.app_dir, '.new').exists()
            d.reject()
        server.chunk_delay = .02; server.payload_size = 4 * 1024 * 1024
        run('newer', drive=cancel)
        server.chunk_delay = 0; server.payload_size = 32

        def protected(d, r):
            expect(d, 'not_writable', 'release_page', 'close')
            assert not d.download_dir.exists()
            assert d.status.text() == app_update.install_problem(d.app_dir)
            d.reject()
        run('newer', prepare=lambda d: (d.app_dir / 'phosphor.exe').unlink(), drive=protected)

        state = root / 'startup'; state.mkdir()
        (state / 'error.txt').write_text('Fixture update failed.', encoding='utf-8')
        warnings = []
        w.warn = lambda *args: warnings.append(args)
        update_dialog.after_start(w, state_dir=state)
        assert warnings == [('Update not installed', 'Fixture update failed.')]
        assert not (state / 'error.txt').exists()
    finally:
        server.stop()
        if previous_url is None: os.environ.pop('PHOSPHOR_UPDATE_URL', None)
        else: os.environ['PHOSPHOR_UPDATE_URL'] = previous_url
        w.force_close = True; w.close()

print('smoke_app_update: OK')
