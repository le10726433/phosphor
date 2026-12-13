import _path
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from tests.unit.scene_versions import downgrade
from types import SimpleNamespace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from _handcheck import PlaybackCapture, check, finish, wait, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.engine.composition import Note, render_song
from phosphor.engine.function_plot import PARAMETRIC_OBJECT
from phosphor.engine.lane_access import get_points, label, set_points
from phosphor.engine.signal_engine import posed_object, render
from phosphor.engine.transforms import FIELDS, ROTATE
from phosphor.storage.app_files import atomic_json, scene_document
from phosphor.storage.project_files import save_project


def rename(field, name):
    field.setText(name)
    field.editingFinished.emit()
    wait(25)


def add_transform_object():
    w.add_object('Cube')
    w.scene_sections.setCurrentIndex(1)
    panel.add_variable_button.click()
    panel.add(ROTATE)
    z = panel.editors[ROTATE][1][[field.name for field in FIELDS[ROTATE]].index('z')]
    z.make_varying('a*10')
    wait(30)


def variable_names():
    return [variable.name for variable in w.scene.shape.transform_variables]


def drag_variable():
    slider = panel.variable_rows[0]['value'].slider.slider
    slider.setSliderDown(True)
    try:
        for fraction in (.55, .70, .90):
            slider.setValue(round(slider.minimum() + fraction * (slider.maximum() - slider.minimum())))
            wait(25)
    finally:
        slider.setSliderDown(False)
    wait(50)


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.remember_recent = w.remember_workspace = False
w.audio.device = SimulatedDevice(48000)
w.apply_signal_preferences(q.DEFAULT_SIGNAL_PREFERENCES)
w.apply_preferences(dict(q.DEFAULT_PREFERENCES, browser_shown=False, panel_width=400))
w.resize(1000, 700)
w.show()
w.show_panel(q.PANEL_SCENE)
panel = w.transform_panel
errors = []
w.error = lambda message: errors.append(str(message))

with tempfile.TemporaryDirectory() as folder:
    with check('t5-01'):
        add_transform_object()
        panel.add_variable_button.click()
        wait(70)
        assert panel.add_variable_button.text() == '+ Variable'
        assert variable_names() == ['a', 'b']
        assert [row['name'].text() for row in panel.variable_rows] == ['a', 'b']
        for row in panel.variable_rows:
            assert all(row[key].isVisible() and row[key].text() for key in ('name', 'low', 'high'))
            box = row['name'].parentWidget()
            remove = box.findChild(QPushButton, 'remove_transform_variable')
            assert remove.isVisible() and remove.text() == '✕' and row['value'].slider.isVisible()
            for caption in box.findChildren(QLabel):
                if caption.isVisible():
                    assert caption.fontMetrics().horizontalAdvance(caption.text()) <= caption.contentsRect().width()
        assert w.panels[q.PANEL_SCENE].horizontalScrollBar().maximum() == 0
        heading = next(caption for caption in panel.findChildren(QLabel) if caption.text() == 'Variables')
        assert heading.isVisible() and heading.mapTo(panel, heading.rect().topLeft()).y() < panel.list.y()

    with check('t5-02'):
        w.commit_scene_history(force=True)
        before = w.scene.shape
        prior = posed_object(0., before)[0]
        slider = panel.variable_rows[0]['value'].slider.slider
        slider.setSliderDown(True)
        try:
            for fraction in (.35, .55, .75):
                slider.setValue(round(slider.minimum() + fraction * (slider.maximum() - slider.minimum())))
                wait(35)
                pose = posed_object(0., w.scene.shape)[0]
                assert not np.allclose(prior, pose), fraction
                prior = pose
        finally:
            slider.setSliderDown(False)
        assert wait_until(lambda: w.undo_action.text() == 'Undo Edit variable', 1500)
        w.shape_list.setFocus()
        w.undo_action.trigger()
        assert w.scene.shape == before

    with check('t5-03'):
        # Use only Path Start so the first sample cannot move because Rotate changed.
        z = panel.editors[ROTATE][1][[field.name for field in FIELDS[ROTATE]].index('z')]
        z.fx_button.click()
        w.scene_sections.setCurrentIndex(0)
        w.path_fields['path_start'].make_varying('a/40')
        w.edit('source', q.FREQUENCY_SOURCE)
        before = render(np.arange(32) / 48000, w.output_settings())[2]
        w.scene_sections.setCurrentIndex(1)
        drag_variable()
        assert w.scene.shape.path_start.expression == 'a/40'
        after = render(np.arange(32) / 48000, w.output_settings())[2]
        assert not np.allclose(after[0], before[0])
        z.make_varying('a*10')

    with check('t5-04'):
        times = np.arange(2400) / 48000
        before = render(times, w.output_settings())[2]
        rename(panel.variable_rows[0]['name'], 'speed')
        assert w.scene.shape.transforms[0].param('z').expression == 'speed*10'
        assert w.scene.shape.path_start.expression == 'speed/40'
        assert np.array_equal(before, render(times, w.output_settings())[2])
        w.undo()
        assert variable_names() == ['a', 'b']

    with check('t5-05'):
        rename(panel.variable_rows[0]['name'], 'b')
        assert variable_names() == ['a', 'b'] and panel.variable_rows[0]['name'].text() == 'a'
        assert 'already' in panel.variable_error.text().lower()
        panel.variable_rows[0]['name'].parentWidget().findChild(QPushButton, 'remove_transform_variable').click()
        assert variable_names() == ['a', 'b']
        message = panel.variable_error.text()
        assert 'still used' in message and ('rotate' in message.lower() or 'start' in message.lower()), message

    with check('t5-07'):
        # Leave Path Start fixed so this item's change only comes from Rotate.
        if w.path_fields['path_start'].varying:
            w.path_fields['path_start'].fx_button.click()
        z = panel.editors[ROTATE][1][[editor.name for editor in FIELDS[ROTATE]].index('z')]
        z.make_varying('a')
        field = panel.variable_rows[0]['value']
        field.make_varying('45*sin(tau*0.5*t)')
        wait(30)
        shape = w.scene.shape
        assert shape.transform_variables[0].expression == '45*sin(tau*0.5*t)'
        w.edit('source', q.FREQUENCY_SOURCE)
        start = posed_object(0., shape)[0]
        try:
            w.play()
            assert wait_until(
                lambda: w.audio.running and .35 < w.inspector.last_pose[0] < 3.
                and not np.allclose(start, posed_object(w.inspector.last_pose[0], w.scene.shape)[0]),
                3500), 'Playback did not display a moving pose different from the starting pose'
            assert not np.allclose(start, posed_object(w.inspector.last_pose[0], w.scene.shape)[0]), (
                w.inspector.last_pose, w.scene.shape.transforms, errors)
        finally:
            w.audio.stop()
        field.fx_button.click()
        wait(30)
        static = w.scene.shape
        assert not static.transform_variables[0].expression and field.slider.isVisible()
        assert np.allclose(posed_object(0., static)[0], posed_object(.5, static)[0])

    with check('t5-06'):
        w.add_object(PARAMETRIC_OBJECT)
        w.scene_sections.setCurrentIndex(0)
        w.function_panel.add_variable()
        w.scene_sections.setCurrentIndex(1)
        panel.add_variable_button.click()
        assert variable_names() == ['b']
        rename(panel.variable_rows[0]['name'], 'a')
        assert variable_names() == ['b'] and 'Parametric equations' in panel.variable_error.text()
        w.scene_sections.setCurrentIndex(0)
        rename(w.function_panel.variable_rows[0]['name'], 'b')
        assert [var.name for var in w.scene.shape.plot.variables] == ['a']
        assert 'Transform › Variables' in w.function_panel.error.text()
        w.scene_sections.setCurrentIndex(1)
        rename(panel.variable_rows[0]['name'], 'k')
        w.scene_sections.setCurrentIndex(0)
        presets = w.function_panel.presets
        w.function_panel.load_preset(next(i for i in range(presets.count())
                                          if presets.itemData(i) == ('builtin', 'Rose (k petals)')))
        assert [var.name for var in w.scene.shape.plot.variables] == ['k_2']
        assert variable_names() == ['k'] and 'renamed k_2' in w.function_panel.error.text()

    w.set_workspace(q.COMPOSER)
    add_transform_object()
    key = ('transform_variable', 0, 'a')
    points = ((0., -.3, 'linear'), (4., 1., 'linear'))
    w.set_project(replace(w.project, notes=(Note(0., 4., 57),), loop_start=0., loop_end=2.))
    w.transform_panel.variable_rows[0]['value'].automate.emit(True)
    w.composer_panel.timeline.set_lane(key, points)
    wait(50)

    with check('t5-08'):
        clip = w.project.clips[w.clip_index]
        assert get_points(clip, key) == points and label(clip, key) == 'Object variable a'
        assert ('transform_variable', 0) in [block.key for block in w.composer_panel.timeline.lane_blocks()]
        project = w.output_project()
        rate = 48000
        machine = replace(w.output_settings(), sample_rate=rate, motion_time_offset=0.)
        count = round(float(project.seconds(project.loop_end)) * rate)
        w.seek_song(0.)
        with PlaybackCapture(w) as playback:
            try:
                w.start_song(count_in=0)
                assert wait_until(lambda: playback.blocks
                                  and playback.blocks[-1][0] + len(playback.blocks[-1][1]) >= count, 6000)
            finally:
                w.stop_song()
        target = Path(folder) / 'variable.wav'
        w.export(path=target, format='WAV', depth=32, rate=rate, range='loop')
        assert wait_until(target.exists, 10000), errors
        exported, actual_rate = sf.read(target, dtype='float32', always_2d=True)
        assert actual_rate == rate and len(exported) == count
        for frame, block, _, _ in playback.blocks:
            if rate // 100 <= frame < count:  # Skip the device's startup fade.
                stop = min(frame + len(block), count)
                np.testing.assert_allclose(block[:stop - frame], exported[frame:stop], atol=1e-6)
        # Compare against the same project with the ramp removed to verify that it affects playback.
        flat = replace(project, clips=(set_points(project.clips[0], key, ()),))
        assert not np.allclose(exported, render_song(np.arange(count) / rate, flat, machine))

    with check('t5-09'):
        w.replace_objects([0], 'Tetrahedron')
        clip = w.project.clips[w.clip_index]
        assert clip.settings.shapes[0].solid == 'Tetrahedron'
        assert get_points(clip, key) == points and variable_names() == ['a']
        assert panel.variable_rows[0]['value'].slider.isVisible()
        times = np.arange(12000) / 48000
        machine = replace(w.output_settings(), sample_rate=48000, motion_time_offset=0.)
        project = w.output_project()
        flat = replace(project, clips=(set_points(clip, key, ()),))
        assert not np.allclose(render_song(times, project, machine), render_song(times, flat, machine))
        w.undo()
        assert w.scene.shape.solid == 'Cube' and get_points(w.project.clips[w.clip_index], key) == points

    with check('t5-10'):
        scene_path = Path(folder) / 'variables.scene.json'
        project_path = Path(folder) / 'variables.project.json'
        w.store_clip_scene()
        original = w.project.clips[w.clip_index].settings.shapes[0]
        save_project(project_path, w.project)
        w.set_workspace('Sandbox')
        w.select_shape(0)
        w.scene_sections.setCurrentIndex(1)
        z = panel.editors[ROTATE][1][[editor.name for editor in FIELDS[ROTATE]].index('z')]
        z.make_varying('a')
        panel.variable_rows[0]['value'].make_varying('2 + sin(t)')
        sandbox_shapes = w.sandbox_scene.settings.shapes
        assert sandbox_shapes[0].transform_variables[0].expression == '2 + sin(t)'
        assert sandbox_shapes[0].transforms[0].param('z').expression == 'a'
        w.sandbox_scene.save(scene_path)
        w.open_scene_path(str(scene_path))
        assert w.scene.settings.shapes == sandbox_shapes
        w.set_workspace(q.COMPOSER)
        w.project_dirty = False
        w.open_project_path(str(project_path))
        clip = w.project.clips[w.clip_index]
        assert clip.settings.shapes[0] == original and get_points(clip, key) == points
        baseline = replace(w.output_settings(), shapes=(q.Shape(solid='Cube'),), drive='frequency')
        legacy = downgrade(scene_document(baseline, 'drawing', ''), 23)  # Last format before transform variables.
        legacy_path = Path(folder) / 'legacy.scene.json'
        atomic_json(legacy_path, legacy)
        w.set_workspace('Sandbox')
        w.open_scene_path(str(legacy_path))
        assert w.scene.path == legacy_path and not w.scene.shape.transform_variables
        times = np.arange(2400) / baseline.sample_rate
        assert np.array_equal(render(times, baseline)[2], render(times, w.output_settings())[2])

w.timer.stop()
w.preferences_save.stop()
w.shutdown_audio()
w.force_close = True
w.release_views()
w.close()
finish()
