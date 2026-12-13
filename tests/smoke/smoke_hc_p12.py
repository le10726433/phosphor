"""Exercise autosave recovery through separate source app processes."""
import _path
import os
import sys
import tempfile
from pathlib import Path
import runpy
import signal
import subprocess
import traceback
from dataclasses import replace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from _handcheck import check, finish, wait_until

APP = Path(__file__).resolve().parents[2] / 'app.py'


def child(mode, root):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
    from phosphor.editor import qt_app as q
    from phosphor.engine.composition import COMPOSER, SANDBOX, Note
    from phosphor.storage import autosave

    project_path = root / 'Large Song.project.json'
    scene_path = root / 'Test Scene.scene.json'
    original_window = q.Window

    def create(options):
        w = original_window(options)
        QApplication.instance().setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)

        def message(prefix):
            return next((box for box in QApplication.topLevelWidgets()
                         if isinstance(box, QMessageBox) and box.isVisible() and box.text().startswith(prefix)), None)

        def refuse_unexpected():
            for box in QApplication.topLevelWidgets():
                if isinstance(box, QMessageBox) and box.isVisible():
                    print(f'Unanswered dialog {box.windowTitle()!r}: {box.text()}', flush=True)
                    box.reject()

        def scenario():
            try:
                # main() disables the automatic timer in offscreen mode.
                # Keep the production writer and explicitly request its tick.
                w.autosave_enabled = True
                w.error = lambda error: (_ for _ in ()).throw(RuntimeError(str(error)))
                if mode in ('crash', 'discard'):
                    autosave.write_lock(w.autosave_dir)
                    w.project_path = project_path
                    w.sandbox_scene.path = scene_path
                    assert w.save_project() and w.save_scene()
                    notes = tuple(Note(i / 4, .25, 48 + i % 24) for i in range(20000))
                    w.set_project(replace(w.project, notes=notes, bpm=137.))
                    if mode == 'crash':
                        w.sandbox_scene.add('Cube')
                    w.autosave_now()
                    assert w.recovery_writer.flush(15)
                    assert autosave.recovery_path(w.autosave_dir, os.getpid(), COMPOSER).exists()
                    if mode == 'crash':
                        assert autosave.recovery_path(w.autosave_dir, os.getpid(), SANDBOX).exists()
                        (root / 'ready').touch()
                        return
                    chosen = []
                    drive = QTimer(w)

                    def discard():
                        box = message('Save the current Composer project')
                        if box is not None:
                            chosen.append(box.text())
                            box.button(QMessageBox.StandardButton.Discard).click()

                    drive.timeout.connect(discard)
                    drive.start(20)
                    deadline = QTimer(w)
                    deadline.setSingleShot(True)
                    deadline.timeout.connect(refuse_unexpected)
                    deadline.start(5000)
                    try:
                        assert w.close()
                    finally:
                        drive.stop()
                        deadline.stop()
                    assert len(chosen) == 1 and 'before exiting' in chosen[0], chosen
                else:
                    restored = []
                    original = w.restore_autosave
                    w.restore_autosave = lambda item: (restored.append(item.workspace), original(item))
                    offers = []
                    drive = QTimer(w)

                    def respond():
                        box = message('Recovery copies were found:')
                        if box is not None:
                            offers.append(box.text())
                            caption = 'Restore' if mode == 'restore' else 'Discard'
                            next(button for button in box.findChildren(QPushButton)
                                 if button.text() == caption).click()

                    drive.timeout.connect(respond)
                    drive.start(20)
                    deadline = QTimer(w)
                    deadline.setSingleShot(True)
                    deadline.timeout.connect(refuse_unexpected)
                    deadline.start(5000)
                    try:
                        options.skip_recovery = False
                        w.offer_autosave()
                    finally:
                        drive.stop()
                        deadline.stop()
                    if mode == 'restore':
                        assert len(offers) == 1 and project_path.name in offers[0] and scene_path.name in offers[0]
                        assert set(restored) == {COMPOSER, SANDBOX}
                        assert w.project_path == project_path and w.sandbox_scene.path == scene_path
                        assert len(w.project.notes) == 20000 and w.project.bpm == 137.
                        assert w.sandbox_scene.settings.shapes[0].solid == 'Cube'
                        assert w.project_dirty and w.sandbox_scene.dirty
                        assert '*' in w.windowTitle() and 'Large Song' in w.windowTitle()
                        w.set_workspace(SANDBOX)
                        assert '*' in w.windowTitle() and 'Test Scene' in w.windowTitle()
                        assert w.save_project() and w.save_scene()
                    else:
                        assert not offers and not restored
                    assert w.close()
                assert not list(w.autosave_dir.glob('*.json'))
            except Exception:
                traceback.print_exc()
                w.force_close = True
                w.close()
                QApplication.exit(1)

        QTimer.singleShot(0, scenario)
        return w

    q.Window = create
    sys.argv = [str(APP), '--workspace', COMPOSER, '--skip-recovery']
    runpy.run_path(str(APP), run_name='__main__')


def run(root, mode, *, crash=False):
    env = dict(os.environ, PHOSPHOR_USER_DIR=str(root / 'user'))
    log = root / f'{mode}.log'
    args = [sys.executable, str(Path(__file__).resolve()), '--child', mode, str(root)]
    with log.open('w') as output, subprocess.Popen(args, env=env, cwd=APP.parent,
                                                   stdout=output, stderr=subprocess.STDOUT) as process:
        try:
            if crash:
                assert wait_until_file(process, root / 'ready'), log.read_text()
                # kill() is SIGKILL on POSIX and TerminateProcess (exit code 1) on Windows, which has no SIGKILL (HF5).
                process.kill()
                assert process.wait(timeout=10) == (-signal.SIGKILL if hasattr(signal, 'SIGKILL') else 1)
            else:
                assert process.wait(timeout=30) == 0, log.read_text()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def wait_until_file(process, path):
    return wait_until(lambda: path.exists() or process.poll() is not None, 25000) and path.exists()


if __name__ == '__main__':
    if '--child' in sys.argv:
        child(sys.argv[2], Path(sys.argv[3]))
    else:
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication([])
        with check('p12-02'), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run(root, 'crash', crash=True)
            run(root, 'restore')
            run(root, 'clean')
        with check('p12-03'), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run(root, 'discard')
            run(root, 'clean')
        finish()
