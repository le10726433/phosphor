"""User-requested release checks and verified update handover."""
import os
import platform
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout)

from phosphor.storage import app_update, app_update_helper
from phosphor.storage.build_info import VERSION


def check_for_updates(window):
    dialog = UpdateDialog(window)
    try:
        window.run_dialog(dialog)
        if dialog.install_plan:
            finish_install(window, dialog)
    finally:
        dialog.deleteLater()


class UpdateDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.kind = app_update.install_kind()
        self.system = sys.platform
        self.machine = platform.machine()
        self.current = VERSION
        self.opener = None
        self.state_dir = app_update.STATE_DIR
        self.download_dir = None
        self.app_dir = app_update.frozen_app_dir() if self.kind == 'windows' else None
        self.open_url = lambda url: QDesktopServices.openUrl(QUrl(url))
        self.open_file = lambda path: (subprocess.Popen(['open', str(path)]) if sys.platform == 'darwin'
                                      else QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        self.ask = window.ask
        self.close_app = window.close
        self.quit_app = QApplication.quit
        self.launch_helper = app_update_helper.launch
        self.powershell = app_update_helper.powershell_path()
        self.install_plan = None
        self.result_data = None
        self._closed = False
        self._result_lock = threading.Lock()
        self._cancel = threading.Event()
        self._result = None
        self._progress = (0, 0)
        self.worker = None
        self.setWindowTitle('Check for updates — phosphor')
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        self.status = QLabel(objectName='update_status')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.notes = QTextBrowser(objectName='update_notes')
        self.notes.setOpenExternalLinks(False)
        self.notes.setOpenLinks(False)
        self.progress = QProgressBar(objectName='update_progress')
        self.trust = QLabel("phosphor checks the download against the SHA-256 checksum published with the release. "
                            "This catches a corrupted or swapped download, but not a compromised GitHub account: the builds are not signed.",
                            objectName='update_trust')
        self.trust.setWordWrap(True)
        font = self.trust.font(); font.setPointSizeF(max(7, font.pointSizeF() - 1)); self.trust.setFont(font)
        for widget in (self.status, self.notes, self.progress, self.trust): layout.addWidget(widget)
        row = QHBoxLayout(); layout.addLayout(row)
        self.buttons = {}
        for name, text, callback in (
                ('install', 'Download and install', self.download),
                ('release_page', 'Open release page', self.release_page),
                ('cancel', 'Cancel', self.cancel), ('restart', 'Install and restart', self.restart),
                ('later', 'Later', self.later), ('close', 'Close', self.reject)):
            button = QPushButton(text, objectName='update_' + name)
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            self.buttons[name] = button
            row.addWidget(button)
        self.timer = QTimer(self); self.timer.setInterval(100); self.timer.timeout.connect(self.poll)
        self.set_state('checking', 'Checking for updates…')
        QTimer.singleShot(0, self.start)

    def set_state(self, state, text):
        self.state = state
        self.status.setText(text)
        working = state in ('checking', 'downloading', 'unpacking')
        self.progress.setVisible(working)
        self.progress.setRange(0, 0)
        visible = {
            'checking': ('cancel',), 'downloading': ('cancel',), 'unpacking': ('cancel',),
            'newer': ('install', 'release_page', 'close'), 'source': ('release_page', 'close'),
            'unsupported': ('release_page', 'close'), 'no_asset': ('release_page', 'close'),
            'no_checksums': ('release_page', 'close'), 'not_writable': ('release_page', 'close'),
            'cancelled': ('install', 'close') if self.result_data and self.result_data.asset else ('close',),
            'verify_failed': ('release_page', 'close'), 'ready': ('restart', 'later'),
        }.get(state, ('close',))
        for name, button in self.buttons.items(): button.setVisible(name in visible)
        self.buttons['close'].setText('Not now' if state in ('newer', 'unsupported', 'no_asset', 'no_checksums', 'not_writable') else 'Close')
        self.notes.setVisible(bool(self.notes.toPlainText()))

    def work(self, function):
        self._cancel = threading.Event()
        self._result = None
        self._progress = (0, 0)
        def run():
            try: result = (True, function())
            except Exception as error: result = (False, error)
            with self._result_lock:
                if self._closed:
                    self.clean_abandoned(result)
                else:
                    self._result = result
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start(); self.timer.start()

    def start(self):
        if self._closed: return
        self.set_state('checking', 'Checking for updates…')
        self.work(lambda: app_update.check(current=self.current, opener=self.opener, system=self.system,
                                           machine=self.machine, kind=self.kind))

    def report_progress(self, done, total):
        self._progress = (done, total)

    def poll(self):
        if self._closed: return
        done, total = self._progress
        if total:
            self.progress.setRange(0, 1000); self.progress.setValue(int(done * 1000 / total))
            self.progress.setFormat((f'Downloading… {done / 1048576:.1f} / {total / 1048576:.1f} MB'
                                     if self.state == 'downloading' else f'Unpacking… {done} / {total}'))
        result = self._result
        if result is None: return
        self._result = None; self.timer.stop()
        ok, value = result
        if self._cancel.is_set() or isinstance(value, app_update.Cancelled):
            cancelled_state = self.state
            if self.kind == 'windows': app_update.discard_pending(self.state_dir, self.app_dir)
            if ok and self.state == 'downloading' and isinstance(value, Path): value.unlink(missing_ok=True)
            message = {'checking': 'Check cancelled.', 'downloading': 'Download cancelled.',
                       'unpacking': 'Installation cancelled.'}[cancelled_state]
            self.set_state('cancelled', message); return
        if not ok:
            self.set_state('verify_failed' if self.state == 'downloading' else 'error', str(value)); return
        if self.state == 'checking': self.offer(value)
        elif self.state == 'downloading':
            if value is None: self.no_checksums(); return
            if self.kind == 'mac':
                try: self.open_file(value)
                except OSError as error: self.set_state('error', str(error)); return
                self.set_state('mac_open', "The verified disk image is open. Quit phosphor, drag the new phosphor onto the old one in Applications (choose Replace), then open it again. phosphor isn't notarized, so the first time macOS may refuse to open it: right-click (or Control-click) phosphor in Applications and choose Open.")
            else:
                other = app_update.other_instances(self.app_dir)
                while other:
                    if not self.ask('Close other copies', f'{len(other)} other phosphor window(s) are running from this folder. Close them, then choose Yes to continue.'):
                        value.unlink(missing_ok=True)
                        self.set_state('cancelled', 'Download cancelled.'); return
                    other = app_update.other_instances(self.app_dir)
                self.set_state('unpacking', 'Unpacking…')
                def unpack():
                    new = app_update.unpack(value, self.app_dir, self.report_progress, self._cancel.is_set)
                    value.unlink(missing_ok=True)
                    return new
                self.work(unpack)
        elif self.state == 'unpacking':
            self.new_dir = value
            self.set_state('ready', f"phosphor {self.result_data.release.version} is ready to install. phosphor will close (you'll be asked to save unsaved work) and reopen as the new version.")

    def offer(self, result):
        self.result_data = result
        if not result.newer:
            self.set_state('up_to_date', f'phosphor {self.current} is up to date.'); return
        release = result.release
        self.notes.setMarkdown(release.notes)
        if self.kind == 'source':
            self.set_state('source', f'phosphor {release.version} is available. This copy runs from source: update it with git pull, then install the requirements again (pip install -r requirements.txt on Windows, pip install -r requirements/requirements-macos.lock.txt on a Mac).'); return
        if self.kind == 'unsupported' or result.asset is None:
            self.set_state('unsupported' if self.kind == 'unsupported' else 'no_asset',
                           f'phosphor {release.version} is available, but there is no ready-made build for this computer ({self.system}/{self.machine}).'); return
        if result.checksums is None: self.no_checksums(); return
        if self.kind == 'windows':
            problem = app_update.install_problem(self.app_dir)
            if not Path(self.powershell).is_file(): problem = 'PowerShell is not available on this computer. Get the update from the release page.'
            if problem: self.set_state('not_writable', problem); return
        self.set_state('newer', f'phosphor {release.version} is available (you have {self.current}).')

    def no_checksums(self):
        self.set_state('no_checksums', f"phosphor {self.result_data.release.version} is available, but this release has no published checksums, so phosphor can't verify a download. Get it from the release page.")

    def download(self):
        self.set_state('downloading', 'Downloading…')
        def fetch():
            hashes = app_update.fetch_checksums(self.result_data.checksums, opener=self.opener)
            digest = hashes.get(self.result_data.asset.name)
            if digest is None: return None
            folder = app_update.prepare_download_dir(self.download_dir)
            return app_update.download(self.result_data.asset, folder, digest, self.report_progress,
                                       self._cancel.is_set, opener=self.opener)
        self.work(fetch)

    def cancel(self):
        self._cancel.set()

    def clean_abandoned(self, result):
        """Clean a completed worker result without accessing any Qt objects."""
        if self.kind == 'windows' and self.app_dir is not None:
            app_update.discard_pending(self.state_dir, self.app_dir)
        ok, value = result if result is not None else (False, None)
        if ok and isinstance(value, Path) and value.is_file():
            value.unlink(missing_ok=True)

    def release_page(self):
        self.open_url(self.result_data.release.page_url)

    def restart(self):
        self.install_plan = dict(version=self.result_data.release.version, token=app_update.new_token(),
                                 new_dir=self.new_dir, app_dir=self.app_dir)
        self.accept()

    def later(self):
        app_update.discard_pending(self.state_dir, self.app_dir)
        self.set_state('later', ''); self.accept()

    def done(self, result):
        with self._result_lock:
            self._closed = True
            self._cancel.set()
            if not self.install_plan:
                if self._result is not None:
                    self.clean_abandoned(self._result)
                    self._result = None
                elif not (self.worker and self.worker.is_alive()):
                    self.clean_abandoned(None)
        self.timer.stop()
        super().done(result)


def finish_install(window, dialog):
    plan = dialog.install_plan
    app_dir = plan['app_dir']
    try:
        app_update.write_pending(dialog.state_dir, plan['token'], plan['version'], app_dir)
        script = app_update_helper.write_script(dialog.state_dir)
        env = app_update_helper.environment(pid=os.getpid(), app_dir=app_dir,
            new_dir=app_update.sibling(app_dir, '.new'), old_dir=app_update.sibling(app_dir, '.old'),
            failed_dir=app_update.sibling(app_dir, '.failed'), state_dir=dialog.state_dir,
            token=plan['token'], version=plan['version'])
    except OSError as error:
        app_update.discard_pending(dialog.state_dir, app_dir)
        window.warn('Update failed', str(error)); return
    if not dialog.close_app():
        app_update.discard_pending(dialog.state_dir, app_dir)
        window.flash('Update cancelled: phosphor stayed open.'); return
    try:
        dialog.launch_helper(script, env, dialog.state_dir)
    except OSError as error:
        QMessageBox.critical(None, 'Update failed', f'phosphor could not start its update helper ({error}). Your current version is unchanged; start phosphor again.')
        app_update.discard_pending(dialog.state_dir, app_dir)
    dialog.quit_app()


def after_start(window, state_dir=None):
    """Finish a previous install locally, without checking releases."""
    try:
        result = app_update.startup(state_dir=state_dir)
        if result.error: window.warn('Update not installed', result.error)
        if result.updated_to: window.flash(f'phosphor was updated to {result.updated_to}.')
    except Exception:
        pass
