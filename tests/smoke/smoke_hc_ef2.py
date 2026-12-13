"""Hand checks for EF2 (choose a model's animation), beyond smoke_model_animation and smoke_model_clips.

ef2-01 the bundled walk cycle's actions in the import dialog, Frame rate 30/15/10, the Transform dropdown;
ef2-02 switching clips while playing keeps the drawing's size and place, Speed, Loop and Mode;
ef2-03 a file with 12 actions: Choose animations comes first, and Cancel cancels the import;
ef2-04 save and reopen keeps the active clip and every clip; a version 30 scene opens with its animation;
ef2-05 two Composer clips holding the same model with different clips each render their own.
"""
import _path  # noqa: F401
import json
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtWidgets import QApplication, QDialog

from _handcheck import check, finish, on_primary_screen, wait
from phosphor.editor import qt_app as q
from phosphor.editor.model_import_dialog import AnimationClipsDialog, ModelImportDialog
from phosphor.engine.composition import COMPOSER, Clip, Note, Project, render_song
from phosphor.engine.mesh_formats import load_model, read_mesh, source_triangles
from phosphor.engine.signal_engine import MODEL_OBJECT, Settings, Shape, render
from phosphor.storage import app_files as af
from tests.unit.scene_versions import downgrade

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
WALK = FIXTURES / 'low_poly_character_walk_cycle' / 'scene.gltf'
RATE = 48000
q.configure_graphics()
app = QApplication([])


def twelve_actions(path):
    """The three-clip tetrahedron with nine more named actions (12 in all)."""
    sys.path.insert(0, str(FIXTURES))
    from make_three_clips import document
    doc = document()
    base = doc['animations']
    doc['animations'] = base + [dict(name=f'Extra {i + 1}', samplers=base[i % 3]['samplers'],
                                     channels=base[i % 3]['channels']) for i in range(9)]
    path.write_text(json.dumps(doc), encoding='utf-8')
    return path


def drawing(settings, start=0., seconds=.5):
    samples = render(start + np.arange(round(seconds * RATE)) / RATE, settings)[2]
    low, high = np.percentile(samples, 2, axis=0), np.percentile(samples, 98, axis=0)
    return (low + high) / 2, high - low


with tempfile.TemporaryDirectory() as folder, \
        patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.remember_workspace = w.remember_recent = False
    try:
        on_primary_screen(w)
        w.resize(1000, 700); w.show(); wait(150)
        model = None

        with check('ef2-01'):
            mesh = read_mesh(WALK)
            dialog = ModelImportDialog(w, mesh, source_triangles(mesh))
            dialog.show()
            deadline = time.monotonic() + 90
            while dialog.ready_result() is None and time.monotonic() < deadline: wait(30)
            names = [dialog.animation.itemText(i) for i in range(dialog.animation.count())]
            rates = [dialog.fps.itemText(i) for i in range(dialog.fps.count())]
            preview = dialog.preview.text()
            result = dialog.ready_result()
            dialog.close()
            # The file's actions that move the mesh (the picker): the walk cycle has two (the rest drive a camera,
            # lights and empties).
            source = mesh.animation_source
            actions = [source.animations[i] for i in source.picker]
            print(f'ef2-01 actions {[a.name for a in actions]}; dropdown {names}; rates {rates}; preview {preview!r}',
                  flush=True)
            assert len(actions) >= 2 and len(names) == len(actions) + 1 and names[0] == 'None (static)', names
            assert rates == ['30 fps', '15 fps', '10 fps'], rates
            assert result is not None and f'Embedded animations: {len(actions)} clips,' in preview and 'MiB' in preview
            model, _ = result
            w.scene.add_model(model); w.sync(); w.commit_scene_history(force=True)
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(1); wait(50)
            panel = w.transform_panel
            items = [panel.animation_clip.itemText(i) for i in range(panel.animation_clip.count())]
            assert len(items) == len(actions) + 1 and 'None (static)' in items, items
            assert panel.animation_clip.isVisible()

        with check('ef2-02'):
            panel = w.transform_panel
            fields = lambda: {key: (widget.currentText() if hasattr(widget, 'currentText') else widget.value())
                              for key, widget in panel.animation_fields.items() if key in ('speed', 'beats', 'mode')}
            panel.animation_fields['speed'].setValue(1.5); panel.animation_fields['mode'].setCurrentText('Ping-pong')
            wait(450)
            before_fields = fields()
            shape = w.scene.shape
            first = model.active_index()
            other = next(i for i in range(len(model.all_clips())) if i != first)
            centre_a, size_a = drawing(w.output_settings())
            w.play(); wait(400)
            panel.animation_clip.setCurrentIndex(panel.animation_clip.findData(other)); wait(300)
            playing = w.audio.running
            w.audio.stop()
            switched = w.scene.shape
            assert switched.model.active_index() == other, (switched.model.active_index(), other)
            assert (switched.position_x, switched.position_y, switched.shape_size) == \
                (shape.position_x, shape.position_y, shape.shape_size)
            assert fields() == before_fields, (fields(), before_fields)
            # The switch draws clip B at once as a fresh object with clip B would: no size or place carried over.
            times = np.arange(RATE // 4) / RATE
            fresh = replace(w.output_settings(), shapes=(replace(shape, model=model.with_active(other)),))
            assert np.array_equal(render(times, w.output_settings())[2], render(times, fresh)[2])
            centre_b, size_b = drawing(w.output_settings())
            print(f'ef2-02 walk cycle, while playing ({playing}): clip {first} → {other} draws '
                  f'{float(np.max(size_b)) / float(np.max(size_a)):.3f}× the size (its EmptyAction keys the armature '
                  f'scale to 1 over the node\'s 0.1685: the file\'s content); fields kept {before_fields}', flush=True)
            assert playing
            # One size and place for every clip: three_clips' Spin, Bounce and Sway all start at the rest pose, so their
            # first pose frame draws exactly as the static model does (a per-clip fit would rescale or move them).
            mesh = read_mesh(FIXTURES / 'three_clips.gltf')
            small = ModelImportDialog(w, mesh, source_triangles(mesh)); small.show()
            deadline = time.monotonic() + 60
            while small.ready_result() is None and time.monotonic() < deadline: wait(20)
            tetra, _ = small.ready_result(); small.close()
            start = np.arange(RATE // 200) / RATE  # 5 ms: the first pose frame.
            first_frames = {('static' if index is None else tetra.all_clips()[index].name): render(start, Settings(
                shapes=(Shape(solid=MODEL_OBJECT, model=tetra.with_active(index), shape_size=.6),)))[2]
                for index in (None, 0, 1, 2)}
            gaps = {name: float(np.max(np.abs(frame - first_frames['static']))) for name, frame in first_frames.items()}
            print(f'ef2-02 three_clips first pose frame against the static model: max |Δ| {gaps}', flush=True)
            assert max(gaps.values()) <= 1e-4, gaps  # Baked poses are float32 (≈2e-6); a refit would be ≈0.1.
            wait(450)
            w.undo(); wait(50)
            assert w.scene.shape.model.active_index() == first, w.scene.shape.model.active_index()
            w.redo(); wait(50)

        with check('ef2-03'):
            path = twelve_actions(root / 'twelve.gltf')
            shown, opened = [], []
            w.run_dialog = lambda dialog: (shown.append(type(dialog).__name__), dialog.reject(),
                                           QDialog.DialogCode.Rejected)[2]
            w.model_import_dialog = lambda *args: opened.append(args) or (_ for _ in ()).throw(AssertionError('opened'))
            count = len(w.scene.settings.shapes)
            w.browser_import_model(path); wait(50)
            del w.run_dialog, w.model_import_dialog
            assert shown == ['AnimationClipsDialog'] and not opened, (shown, opened)
            assert len(w.scene.settings.shapes) == count, 'Cancel must leave the scene as it was'

        with check('ef2-04'):
            target = root / 'walk.scene.json'
            active = w.scene.shape.model.active_index()
            w.scene.path = target
            assert w.save_scene()
            w.scene.settings = replace(w.scene.settings, shapes=()); w.scene.mark_saved()
            w.open_scene_path(str(target)); wait(50)
            reopened = w.scene.settings.shapes[-1].model
            assert reopened.active_index() == active and len(reopened.all_clips()) == len(model.all_clips())
            w.scene.selected = len(w.scene.settings.shapes) - 1; w.sync(); wait(30)
            assert w.transform_panel.animation_clip.count() == len(model.all_clips()) + 1
            # A scene saved by 0.93.21 (version 30): one unnamed animation, no clip list.
            single = replace(model, clips=(), animation=replace(model.animation, name=''))
            old_settings = Settings(shapes=(Shape(solid=MODEL_OBJECT, model=single),))
            old = downgrade(af.scene_document(old_settings, 'drawing', ''), af.MODEL_CLIPS_VERSION - 1)
            assert old['version'] == 30
            old_path = root / 'walk-0.93.21.scene.json'
            old_path.write_text(json.dumps(old), encoding='utf-8')
            w.scene.mark_saved(); w.open_scene_path(str(old_path)); wait(50)
            opened = w.scene.settings.shapes[0].model
            assert opened.animation is not None and opened.animation.data == model.animation.data
            times = np.arange(RATE // 2) / RATE
            assert np.array_equal(render(times, w.scene.settings)[2], render(times, old_settings)[2])
            moving = render(.5 + times, w.scene.settings)[2]
            assert not np.allclose(moving, render(times, w.scene.settings)[2]), 'the animation must play'

        with check('ef2-05'):
            a, b = model.with_active(0), model.with_active(1)
            clips = (Clip(0., 4., Settings(shapes=(Shape(solid=MODEL_OBJECT, model=a),))),
                     Clip(4., 4., Settings(shapes=(Shape(solid=MODEL_OBJECT, model=b),))))
            project = Project(bpm=120., notes=(Note(0., 8., 57),), clips=clips)
            w.set_workspace(COMPOSER); w.set_project(project); w.commit_history(); wait(50)
            machine = replace(w.output_settings(), sample_rate=RATE)
            span = np.arange(RATE // 2) / RATE
            first_clip, second_clip = render_song(.25 + span, w.project, machine), render_song(2.25 + span, w.project, machine)
            swapped = replace(w.project, clips=(replace(clips[0], settings=clips[1].settings),
                                                replace(clips[1], settings=clips[0].settings)))
            assert not np.allclose(first_clip, render_song(.25 + span, swapped, machine)), 'clip 1 plays its own clip'
            assert not np.allclose(second_clip, render_song(2.25 + span, swapped, machine)), 'clip 2 plays its own clip'
            assert w.project.clips[0].settings.shapes[0].model.active_index() == 0
            assert w.project.clips[1].settings.shapes[0].model.active_index() == 1
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
