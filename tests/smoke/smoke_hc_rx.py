"""Hand checks for RX1 (Axes on Rotate and Spin, scene and object frames) and RX2 (scene transforms), beyond
smoke_object_axes and smoke_scene_transforms.

rx2-01 three objects turn and recede together and stay whole; rx2-02 chord envelopes shrink toward the object's turned
centre; rx2-03 Redo and the clip's render follow a scene lane; rx2-04 a version 32 scene opens without a stack;
rx1-01 Spin in place against View; rx1-02 the second turn follows the tilted axis; rx1-03 old scenes and projects
read as Axes View; rx1-04 no frames in Trace only, the pop-out or an exported frame.
"""
import _path  # noqa: F401
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, on_primary_screen, wait
from phosphor.audio.audio_preview import select_signal
from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER, SANDBOX, Clip, Note, Project, render_song
from phosphor.engine.lane_access import blocks, get_points, set_points
from phosphor.engine.signal_engine import Settings, Shape, inspect_plan, render
from phosphor.engine.transforms import (OBJECT_AXES, PERSPECTIVE, ROTATE, SPIN, TRANSLATE, VIEW_AXES, Param,
                                        apply_stack, new_transform)
from phosphor.storage import app_files as af, project_files as pf
from tests.unit.scene_versions import downgrade, downgrade_project

q.configure_graphics()
surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
app = QApplication([])
RATE = 48000


def step(kind, axes=VIEW_AXES, **values):
    transform = new_transform(kind, axes=axes) if kind in (ROTATE, SPIN) else new_transform(kind)
    for name, value in values.items():
        transform = transform.with_param(name, Param(value))
    return transform


def per_object(shapes, stack=(), frame=0):
    """Per object: its path points (2D) at one pose frame, and the objects left off the path."""
    plan, provenance = inspect_plan(frame, 60., shapes, 'No changes', 8., scene_stack=stack)
    owner = np.asarray(provenance.part_shape)[np.asarray(provenance.part_of)]
    return [plan[0][owner == i] for i in range(len(shapes))], provenance.absent


def width(points):
    return float(np.ptp(points[:, 0]))


TIMES = np.arange(4800) / RATE


def alone(shapes, index, stack=(), start=0.):
    """One object's drawing (the others muted, so they leave its share), under the scene stack."""
    solo = tuple(replace(shape, muted=j != index) for j, shape in enumerate(shapes))
    return render(start + TIMES, Settings(shapes=solo, scene_stack=stack))[2]


with tempfile.TemporaryDirectory() as folder, \
        patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=SANDBOX))
    w.remember_workspace = w.remember_recent = False
    try:
        on_primary_screen(w)
        w.resize(1000, 700); w.show(); wait(150); w.timer.stop()

        with check('rx2-01'):
            for name, x, y in (('Cube', -.5, 0.), ('Cube', .5, 0.), ('Cube', 0., .5)):
                w.add_object(name)
                w.scene.settings = replace(w.scene.settings, shapes=w.scene.settings.shapes[:-1] + (
                    replace(w.scene.settings.shapes[-1], position_x=x, position_y=y, shape_size=.25),))
            w.sync(); w.commit_scene_history(force=True)
            shapes = w.scene.settings.shapes
            assert len(shapes) == 3
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(2); wait(30)
            w.overlay(0.); before_axes = np.array(w.frame_triads['scene'][1])
            stack = (step(ROTATE, y=30.), step(PERSPECTIVE))
            w.scene_transforms_changed(stack); w.commit_scene_history(force=True); wait(30)
            assert [t.kind for t in w.scene.settings.scene_stack] == [ROTATE, PERSPECTIVE]
            flat, _ = per_object(shapes)
            turned, absent = per_object(shapes, w.scene.settings.scene_stack)
            # Each stays whole: every object is on the path with all its points.
            assert not absent and [len(p) for p in turned] == [len(p) for p in flat], (absent, [len(p) for p in turned])
            # Together: the side objects swing toward the centre (one shared turn, not each about its own centre)
            # and recede unequally (one nearer, one farther); the top object stays on the centre line.
            stack = w.scene.settings.scene_stack
            drawn = [alone(shapes, i, stack) for i in range(3)]
            plain = [alone(shapes, i) for i in range(3)]
            left, right, top = (d.mean(axis=0) for d in drawn)
            flat_left, flat_right, _ = (d.mean(axis=0) for d in plain)
            # One shared turn about the scene centre: the side objects come in toward the centre line together.
            inward = (abs(left[0]) + abs(right[0])) / (abs(flat_left[0]) + abs(flat_right[0]))
            assert inward < .95, (left, right, flat_left, flat_right)
            # Perspective: one side nearer (larger), the other farther (smaller).
            sizes = [width(d) for d in drawn]
            assert abs(sizes[0] - sizes[1]) > .05 * max(sizes[:2]), sizes
            assert abs(width(plain[0]) - width(plain[1])) <= .01 * width(plain[0])
            assert abs(top[0]) < .1 * abs(flat_right[0]), top
            print(f'rx2-01 centres {np.round([left, right, top], 3).tolist()} widths {np.round(sizes, 3).tolist()}', flush=True)
            # The dashed S frame turns with them.
            w.overlay(0.); after_axes = np.array(w.frame_triads['scene'][1])
            assert not np.allclose(after_axes, before_axes), (before_axes, after_axes)

        with check('rx2-04'):
            document = af.scene_document(replace(Settings(shapes=(Shape(position_x=.3, shape_size=.4),)),
                                                 drive='notes'), 'drawing', '')
            old = downgrade(document, af.SCENE_STACK_VERSION - 1)
            assert 'stack' not in old and old['version'] == 32
            path = root / 'before-rx2.scene.json'
            path.write_text(json.dumps(old), encoding='utf-8')
            w.scene.mark_saved(); w.open_scene_path(str(path)); wait(30)
            assert w.scene.settings.scene_stack == (), w.scene.settings.scene_stack
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(2); wait(30)
            assert w.scene_transform_panel.list.count() == 0
            times = np.arange(RATE // 4) / RATE
            same = af.scene_from_document(document)[0]
            assert np.array_equal(render(times, w.scene.settings)[2], render(times, same)[2])

        with check('rx1-01'):
            cube = Shape(transforms=(step(TRANSLATE, x=.5), step(SPIN, axes=OBJECT_AXES, y=.25)), shape_size=.4)
            centres = {}
            for axes in (OBJECT_AXES, VIEW_AXES):
                shape = replace(cube, transforms=(cube.transforms[0], replace(cube.transforms[1], axes=axes)))
                centres[axes] = [alone((shape,), 0, start=t).mean(axis=0) for t in (0., .5, 1., 1.5)]
            spread = lambda points: float(np.max(np.linalg.norm(np.array(points) - points[0], axis=1)))
            assert spread(centres[OBJECT_AXES]) < .05 * np.linalg.norm(centres[OBJECT_AXES][0]), centres[OBJECT_AXES]
            assert spread(centres[VIEW_AXES]) > .2 * np.linalg.norm(centres[VIEW_AXES][0]), centres[VIEW_AXES]
            # The object frame sits on the cube and turns with it.
            w.scene.settings = replace(w.scene.settings, shapes=(cube,), scene_stack=()); w.scene.selected = 0; w.sync()
            frames = []
            for seconds in (0., 1.):
                w.overlay(seconds); frames.append(w.frame_triads['object'])
            assert np.allclose(frames[0][0], frames[1][0], atol=.5), (frames[0][0], frames[1][0])
            assert not np.allclose(frames[0][1], frames[1][1], atol=1.), 'the object frame must turn'
            scope = w.host.scope
            assert frames[0][0][0] > scope.width() / 2 + 5 and abs(frames[0][0][1] - scope.height() / 2) < 5, frames[0][0]

        with check('rx1-02'):
            tilt = step(ROTATE, axes=OBJECT_AXES, x=35.)
            both = step(ROTATE, axes=OBJECT_AXES, x=35., y=50.)
            axis = np.array([[0., 1., 0.]])
            tilted = apply_stack(axis, (tilt,), 0.)[0][0]
            turned = apply_stack(axis, (both,), 0.)[0][0]
            assert np.allclose(tilted, turned, atol=1e-9), (tilted, turned)  # The Y turn keeps the tilted Y axis.
            extrinsic = apply_stack(axis, (replace(both, axes=VIEW_AXES),), 0.)[0][0]
            assert not np.allclose(extrinsic, turned, atol=1e-3), 'View axes must differ'
            # The object frame's Y arrow is that tilted axis.
            w.scene.settings = replace(w.scene.settings, shapes=(Shape(transforms=(both,), shape_size=.4),)); w.sync()
            w.overlay(0.)
            arrow = np.array(w.frame_triads['object'][1][1])
            assert np.allclose(arrow, [tilted[0] * 39, -tilted[1] * 39], atol=1e-6), (arrow, tilted)

        with check('rx1-03'):
            steps = (step(ROTATE, x=20., y=40.), step(SPIN, z=.5))
            document = af.scene_document(replace(Settings(shapes=(Shape(transforms=steps, shape_size=.4),)),
                                                 drive='notes'), 'drawing', '')
            old = downgrade(document, af.AXES_VERSION - 1)
            path = root / 'before-rx1.scene.json'
            path.write_text(json.dumps(old), encoding='utf-8')
            w.scene.mark_saved(); w.open_scene_path(str(path)); wait(30)
            opened = w.scene.settings.shapes[0]
            assert [t.axes for t in opened.transforms] == [VIEW_AXES, VIEW_AXES], [t.axes for t in opened.transforms]
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(1); w.scene.selected = 0; w.sync(); wait(30)
            boxes = w.transform_panel.axes_boxes
            assert boxes[ROTATE].currentText() == 'View', boxes[ROTATE].currentText()
            times = np.arange(RATE // 4) / RATE
            view_render = render(times, replace(Settings(shapes=(Shape(transforms=steps, shape_size=.4),)), drive='notes'))[2]
            assert np.array_equal(render(times, w.scene.settings)[2], view_render)
            project = Project(notes=(Note(0., 4., 60),), clips=(Clip(0., 4., Settings(shapes=(Shape(transforms=steps),))),))
            saved = downgrade_project(pf.project_document(project), af.AXES_VERSION - 1)
            loaded = pf.project_from_document(saved)
            assert [t.axes for t in loaded.clips[0].settings.shapes[0].transforms] == [VIEW_AXES, VIEW_AXES]
            song = np.arange(RATE // 4) / RATE
            assert np.array_equal(render_song(song, loaded, Settings()), render_song(song, project, Settings()))

        with check('rx1-04'):
            w.scene.settings = replace(w.scene.settings, shapes=(Shape(shape_size=.4),)); w.scene.selected = 0; w.sync()
            w.tick(); wait(30)
            assert w.host.scope.overlays, 'the frames are drawn in the editor'
            w.set_immersive(True); wait(400); w.tick(); wait(30)
            assert w.host.scope.overlays == [], 'no overlays in Trace only'
            w.set_immersive(False); wait(400)
            w.pop_out(); wait(400); w.tick(); wait(30)
            assert w.monitor_window.host.scope.overlays == [] and w.host.scope.overlays == [], 'no overlays popped out'
            w.pop_in(); wait(300)
            # An exported frame: the video renderer draws the samples only. The S frame's corner stays dark.
            from phosphor.display.video_renderer import VideoRenderer
            samples = render(np.arange(RATE) / RATE, w.output_settings())[2]
            prefs = dict(q.DEFAULT_PREFERENCES, show_grid=False, crt_scanlines=False)
            with VideoRenderer(prefs, 320, 320, 30, samples, RATE) as renderer:
                for k in range(11): image = renderer.frame(k)
            pixels = np.frombuffer(image.constBits(), np.uint8).reshape(320, image.bytesPerLine() // 4, 4)[:, :320, :3]
            corner = pixels[320 - 110:320 - 20, 20:110]
            assert int(corner.max()) < 40, ('something drawn where the S frame sits', int(corner.max()))

        with check('rx2-02'):
            # An off-centre object under a scene Rotate Z 30, chords on: a quiet note draws the shape smaller (its
            # envelope times velocity) about the object's turned centre, so the centre stays put while the size falls.
            shape = Shape(position_x=.5, shape_size=.3)
            settings = Settings(shapes=(shape,), scene_stack=(step(ROTATE, z=30.),))
            notes = (Note(0., 2., 57, 1.), Note(2., 2., 57, .3), Note(4., 2., 57, 1.), Note(4., 2., 64, .3))
            song = Project(bpm=120., notes=notes, clips=(Clip(0., 6., settings),), chords=True, velocity=True)
            machine = replace(Settings(), sample_rate=RATE)
            def window(start):
                samples = render_song(start + np.arange(RATE // 20) / RATE, song, machine)
                centre = samples.mean(axis=0)
                return centre, float(np.sqrt(((samples - centre)**2).sum(axis=1).mean()))
            (loud, loud_size), (quiet, quiet_size), (chord, chord_size) = window(.3), window(1.3), window(2.3)
            assert quiet_size < .5 * loud_size, (loud_size, quiet_size)
            for centre in (quiet, chord):
                assert np.linalg.norm(centre - loud) < .05 * np.linalg.norm(loud), ('the centre moved', loud, centre)
            angle = np.degrees(np.arctan2(loud[1], loud[0]))
            assert abs(angle - 30.) < 3., ('centre not turned with the scene', loud, angle)
            print(f'rx2-02 sizes loud {loud_size:.4f} quiet {quiet_size:.4f} chord {chord_size:.4f}; '
                  f'centres {np.round([loud, quiet, chord], 4).tolist()}', flush=True)

        with check('rx2-03'):
            w.set_workspace(COMPOSER)
            w.set_project(Project(bpm=120., notes=(Note(0., 8., 57),), clips=(Clip(0., 8., Settings(shapes=(Shape(),))),)))
            w.select_clip(0); w.commit_history(); wait(450)
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentIndex(2); wait(30)
            w.scene_transform_panel.add(ROTATE); wait(450)
            stack = w.scene.settings.scene_stack  # Y 30, as in Turn the whole scene: the lane is a gain on it.
            w.scene_transforms_changed((stack[0].with_param('y', Param(30.)),) + stack[1:]); wait(450)
            w.scene_transform_panel.automate.emit(0, 'y', True); wait(450)
            key = ('scene_transform', 0, 'y')
            clip = w.project.clips[0]
            assert blocks(clip)[0].title == 'Scene › 1. Rotate', [b.title for b in blocks(clip)]
            drawn = set_points(clip, key, ((0., 0., 'linear'), (8., 1., 'linear')))
            w.set_project(replace(w.project, clips=(drawn,))); w.commit_history(); wait(450)
            lane = get_points(w.project.clips[0], key)
            w.undo(); wait(30); assert get_points(w.project.clips[0], key) != lane
            w.redo(); wait(30); assert get_points(w.project.clips[0], key) == lane
            machine = replace(w.output_settings(), sample_rate=RATE)
            def cycle(beat):
                start = float(w.project.seconds(beat))
                return render_song(start + np.arange(RATE // 30) / RATE, w.project, machine)
            flat = replace(w.project, clips=(set_points(w.project.clips[0], key, ()),))
            assert not np.allclose(cycle(6.), cycle(.5)), 'the clip must play the lane'
            still = lambda beat: render_song(float(flat.seconds(beat)) + np.arange(RATE // 30) / RATE, flat, machine)
            assert not np.allclose(cycle(6.), still(6.))
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
