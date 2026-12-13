"""Hand check hf4-02 (HF4 Recovery still works): a source app with a big Composer project and a Sandbox scene holding
a 3D model is ended with SIGKILL (what Activity Monitor's Force Quit sends) after its autosave; a relaunch's Restore
brings both back equal, document for document, to what the killed app held.

Separate app processes as in smoke_hc_p12; the model is the walk-cycle fixture (an animated glTF).
"""
import _path  # noqa: F401
import json
import os
import runpy
import signal
import subprocess
import sys
import tempfile
import traceback
from dataclasses import replace
from pathlib import Path

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from _handcheck import check, finish, wait_until

APP = Path(__file__).resolve().parents[2] / 'app.py'
MODEL = Path(__file__).resolve().parents[1] / 'fixtures' / 'low_poly_character_walk_cycle' / 'scene.gltf'


def documents(w):
    from phosphor.storage.app_files import scene_document
    from phosphor.storage.project_files import project_document
    scene = w.sandbox_scene
    return dict(project=project_document(w.project), scene=scene_document(scene.settings, scene.mode, scene.device))


def child(mode, root):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
    from phosphor.editor import qt_app as q
    from phosphor.engine.composition import COMPOSER, SANDBOX, Note
    from phosphor.engine.mesh_formats import load_model
    from phosphor.storage import autosave

    project_path = root / 'Big Song.project.json'
    scene_path = root / 'Model Scene.scene.json'
    expected_path = root / 'expected.json'
    original_window = q.Window

    def create(options):
        w = original_window(options)
        QApplication.instance().setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)

        def scenario():
            try:
                w.autosave_enabled = True
                w.error = lambda error: (_ for _ in ()).throw(RuntimeError(str(error)))
                if mode == 'crash':
                    autosave.write_lock(w.autosave_dir)
                    w.project_path = project_path
                    w.sandbox_scene.path = scene_path
                    assert w.save_project() and w.save_scene()
                    # The big project, then edits after its save.
                    notes = tuple(Note(i / 4, .25, 48 + i % 24, .5 + (i % 5) / 10) for i in range(20000))
                    w.set_project(replace(w.project, notes=notes, bpm=131.)); w.commit_history()
                    w.set_project(replace(w.project, notes=w.project.notes[:-1] + (Note(4999.75, .5, 72, .9),)))
                    w.commit_history()
                    # The Sandbox scene with a 3D model (as File › Import model gives it), then an edit.
                    model, _ = load_model(MODEL, None)
                    w.sandbox_scene.add_model(model)
                    shape = w.sandbox_scene.settings.shapes[-1]
                    w.sandbox_scene.settings = replace(w.sandbox_scene.settings, shapes=w.sandbox_scene.settings.shapes[:-1]
                                                       + (replace(shape, position_x=.2, shape_size=.7),))
                    assert w.sandbox_scene.settings.shapes[-1].solid == '3D model'
                    w.autosave_now()
                    assert w.recovery_writer.flush(30)
                    assert autosave.recovery_path(w.autosave_dir, os.getpid(), COMPOSER).exists()
                    assert autosave.recovery_path(w.autosave_dir, os.getpid(), SANDBOX).exists()
                    expected_path.write_text(json.dumps(documents(w)), encoding='utf-8')
                    (root / 'ready').touch()
                    return
                restored, offers = [], []
                original = w.restore_autosave
                w.restore_autosave = lambda item: (restored.append(item.workspace), original(item))
                drive = QTimer(w)

                def respond():
                    box = next((box for box in QApplication.topLevelWidgets() if isinstance(box, QMessageBox)
                                and box.isVisible() and box.text().startswith('Recovery copies were found:')), None)
                    if box is not None:
                        offers.append(box.text())
                        next(b for b in box.findChildren(QPushButton) if b.text() == 'Restore').click()

                drive.timeout.connect(respond); drive.start(20)
                try:
                    options.skip_recovery = False
                    w.offer_autosave()
                finally:
                    drive.stop()
                assert len(offers) == 1 and set(restored) == {COMPOSER, SANDBOX}, (offers, restored)
                assert w.project_path == project_path and w.sandbox_scene.path == scene_path
                expected = json.loads(expected_path.read_text(encoding='utf-8'))
                got = json.loads(json.dumps(documents(w)))
                assert got['project'] == expected['project'], 'the restored project differs'
                assert got['scene'] == expected['scene'], 'the restored scene differs'
                assert len(w.project.notes) == 20000 and w.sandbox_scene.settings.shapes[-1].solid == '3D model'
                print(f'hf4-02 restored {len(w.project.notes)} notes and a {len(w.sandbox_scene.settings.shapes)}-object '
                      f'scene; documents equal ({len(json.dumps(got))} bytes)', flush=True)
                assert w.save_project() and w.save_scene()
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
                ready = root / 'ready'
                assert wait_until(lambda: ready.exists() or process.poll() is not None, 60000) and ready.exists(), \
                    log.read_text()
                process.kill()
                assert process.wait(timeout=10) == (-signal.SIGKILL if hasattr(signal, 'SIGKILL') else 1)
            else:
                assert process.wait(timeout=60) == 0, log.read_text()
                print(''.join(line for line in log.read_text().splitlines(True) if line.startswith('hf4-02')), end='')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


if __name__ == '__main__':
    if '--child' in sys.argv:
        child(sys.argv[2], Path(sys.argv[3]))
    else:
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication([])
        with check('hf4-02'), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run(root, 'crash', crash=True)
            run(root, 'restore')
        finish()
