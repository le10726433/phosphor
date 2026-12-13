"""Baked clip choices, static playback, undo and bounded import selection."""
import _path  # noqa: F401
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox
from PySide6.QtTest import QTest
from phosphor.editor import qt_app as q
from phosphor.editor.model_import_dialog import ModelImportDialog, AnimationClipsDialog
from phosphor.engine.mesh_formats import read_mesh, source_triangles, AnimationInfo

q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.show()
dialog = chooser = None
try:
    mesh = read_mesh(Path(__file__).parents[1] / 'fixtures/three_clips.gltf')
    dialog = ModelImportDialog(w, mesh, source_triangles(mesh))
    dialog.show()
    deadline = time.monotonic()+60
    while dialog.ready_result() is None and time.monotonic() < deadline:
        QTest.qWait(20)
    result = dialog.ready_result()
    assert result is not None, dialog.preview.text()
    model, report = result
    assert len(model.all_clips()) == 3
    assert 'Embedded animations: 3 clips,' in dialog.preview.text()
    assert 'MiB at 30 fps' in dialog.preview.text()
    dialog.close()
    w.scene.add_model(model); w.sync(); w.commit_history()
    w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(1)
    w.resize(1000, 700); QTest.qWait(50)
    panel = w.transform_panel
    assert panel.animation_clip.count() == 4
    assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
    # The longest clip (2) starts active; first choose clip 0 to exercise a real switch.
    panel.animation_clip.setCurrentIndex(1); w.commit_history()
    old = w.scene.shape.model.active_index()
    panel.animation_clip.setCurrentIndex(3)
    assert w.scene.shape.model.active_index() == 2
    w.undo()
    assert w.scene.shape.model.active_index() == old
    panel.animation_clip.setCurrentIndex(0)
    assert w.scene.shape.model.animation is None
    assert len(w.scene.shape.model.all_clips()) == 3
    assert all(not field.isVisible() for field in panel.animation_fields.values())
    assert panel.animation_clip.isVisible()
    fake = SimpleNamespace(picker=tuple(range(12)),
                           animations=tuple(AnimationInfo(f'Clip {i}', float(i+1), 2) for i in range(12)))
    chooser = AnimationClipsDialog(w, fake, 10); chooser.show()
    ok = chooser.buttons.button(QDialogButtonBox.StandardButton.Ok)
    assert len(chooser.chosen()) == 10 and ok.isEnabled()
    assert chooser.chosen() == tuple(range(2, 12))
    chooser.list.item(0).setCheckState(Qt.CheckState.Checked)
    assert len(chooser.chosen()) == 11 and not ok.isEnabled()
    chooser.list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert ok.isEnabled()
finally:
    if dialog is not None: dialog.close()
    if chooser is not None: chooser.close()
    w.timer.stop(); w.shutdown_audio(); w.release_views()
    w.force_close = True; w.close(); app.processEvents()
print('Model clip import, switching, static playback, undo and 1000x700 layout passed.')
