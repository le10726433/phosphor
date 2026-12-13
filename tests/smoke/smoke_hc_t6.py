import _path
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtWidgets import QApplication

from _handcheck import (PlaybackCapture, bring_to_front, check, finish, hover, mouse_move, to_screen,
                        wait, wait_until)
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.engine.composition import Note, render_song
from phosphor.engine.function_plot import PARAMETRIC_OBJECT
from phosphor.engine.lane_access import get_points, set_points
from phosphor.engine.signal_engine import posed_object
from phosphor.engine.transforms import FIELDS, ROTATE, SCALE


def action(menu, text):
    return next(entry for entry in menu.actions() if entry.text() == text)


def trigger(menu, *path):
    for title in path[:-1]:
        menu = action(menu, title).menu()
    choice = action(menu, path[-1])
    assert choice.isEnabled(), path
    choice.trigger()
    wait(30)


def saved_menu(panel):
    return panel.build_saved_menu(panel.saved_menu)


def window(path, workspace='Sandbox'):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
    w.remember_recent = w.remember_workspace = False
    w.apply_signal_preferences(q.DEFAULT_SIGNAL_PREFERENCES)
    w.audio.device = SimulatedDevice(48000)
    w.resize(1000, 700)
    w.show()
    w.show_panel(q.PANEL_SCENE)
    w.scene_sections.setCurrentIndex(1)
    w.transform_panel.set_presets_path(path)
    wait(50)
    return w


def close(w):
    w.timer.stop()
    w.shutdown_audio()
    w.force_close = True
    w.release_views()
    w.close()


def number(panel, kind, name):
    return panel.editors[kind][1][[field.name for field in FIELDS[kind]].index(name)]


def build_object(w):
    w.add_object('Cube')
    panel = w.transform_panel
    panel.add_variable_button.click()
    panel.add(ROTATE)
    number(panel, ROTATE, 'z').make_varying('a*10')
    panel.add(SCALE)
    wait(30)


q.configure_graphics()
app = QApplication([])
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / 'transform-presets.json'
    w = window(path)
    panel = w.transform_panel
    questions, warnings = [], []
    panel.warn = lambda title, message: warnings.append(message)
    panel.confirm = lambda title, message: True
    build_object(w)
    assert panel.save_step(0, 'Spin a') and panel.save_stack('Spin and scale')

    with check('t6-01'):
        labels = [item.text() for item in saved_menu(panel).actions()]
        assert labels.index('Steps') < labels.index('Spin a') < labels.index('Stacks')

    with check('t6-02'):
        labels = [item.text() for item in saved_menu(panel).actions()]
        assert labels.index('Stacks') < labels.index('Spin and scale')
        before = path.read_bytes()
        panel.ask_text = lambda *args: ('Spin and scale', True)
        panel.confirm = lambda title, message: questions.append(message) or False
        trigger(panel.build_step_menu(0), 'Save stack…')
        assert len(questions) == 1 and 'Replace the saved transform "Spin and scale"' in questions[0]
        assert path.read_bytes() == before
        panel.confirm = lambda title, message: True

    with check('t6-03'):
        panel.select(0)
        before = w.scene.shape
        trigger(saved_menu(panel), 'Spin a')
        inserted = w.scene.shape
        assert inserted.transforms[1].param('z').expression == 'a_2*10'
        assert w.undo_action.text() == 'Undo Insert saved step'
        slider = panel.variable_rows[1]['value'].slider.slider
        slider.setSliderDown(True)
        for part in (.6, .75, .9):
            slider.setValue(round(slider.maximum() * part))
            wait(20)
        slider.setSliderDown(False)
        wait(50)
        assert w.scene.shape.transform_variables[0] == inserted.transform_variables[0]
        assert w.scene.shape.transform_variables[1].value != inserted.transform_variables[1].value
        assert w.scene.shape.transforms[0].param('z').expression == 'a*10'
        moved = w.scene.shape
        for index, should_move in ((0, False), (1, True)):
            old_pose = posed_object(0., replace(inserted, transforms=(inserted.transforms[index],)))[0]
            new_pose = posed_object(0., replace(moved, transforms=(moved.transforms[index],)))[0]
            assert bool(not np.allclose(old_pose, new_pose)) == should_move
        w.undo()
        assert w.scene.shape == inserted
        w.undo()
        assert w.scene.shape == before

    with check('t6-04'):
        before = w.scene.shape
        trigger(saved_menu(panel), 'Spin and scale', 'Append to stack')
        appended = w.scene.shape
        assert [step.kind for step in appended.transforms] == [ROTATE, SCALE] * 2
        assert appended.transforms[:2] == before.transforms
        assert w.undo_action.text() == 'Undo Insert saved stack'
        trigger(saved_menu(panel), 'Spin and scale', 'Replace stack')
        swapped = w.scene.shape
        assert [step.kind for step in swapped.transforms] == [ROTATE, SCALE]
        assert swapped.transform_variables[:len(appended.transform_variables)] == appended.transform_variables
        assert w.undo_action.text() == 'Undo Replace with saved stack'
        w.undo()
        assert w.scene.shape == appended
        w.undo()
        assert w.scene.shape == before

    with check('t6-10'):
        area = w.panels[q.PANEL_SCENE]
        assert area.horizontalScrollBar().maximum() == 0
        assert app.platformName() == 'cocoa', 'needs native'
        bring_to_front(w)
        area.ensureWidgetVisible(panel.add_button)
        menu = panel.add_button.menu()
        mouse_move(*to_screen(panel.add_button, panel.add_button.rect().center()))  # Where the click was (see hover).
        wait(40)
        menu.popup(panel.add_button.mapToGlobal(panel.add_button.rect().bottomLeft()))
        try:
            assert wait_until(menu.isVisible, 1500)
            hover(menu, action(menu, 'Saved'))
            assert wait_until(panel.saved_menu.isVisible, 2000)
            saved = panel.saved_menu
            choice = action(saved, 'Spin and scale')
            stack_menu = choice.menu()
            hover(saved, choice)
            assert wait_until(stack_menu.isVisible, 2000)
            for popup in (menu, saved, stack_menu):
                assert popup.screen().availableGeometry().contains(popup.frameGeometry()), popup.title()
        finally:
            menu.close()

    with check('t6-08'):
        w.add_object(PARAMETRIC_OBJECT)
        w.function_panel.add_variable()
        assert [var.name for var in w.scene.shape.plot.variables] == ['a']
        trigger(saved_menu(panel), 'Spin a')
        assert [var.name for var in w.scene.shape.transform_variables] == ['a_2']
        assert w.scene.shape.transforms[0].param('z').expression == 'a_2*10'
        assert 'renamed a_2' in panel.error.text() and 'Parametric equations' in panel.error.text()

    with check('t6-05'):
        w.select_shape(0)
        panel.select(0)
        trigger(saved_menu(panel), 'Spin a')
        shapes = w.scene.settings.shapes
        scale_index = next(i for i, step in enumerate(w.scene.shape.transforms) if step.kind == SCALE)
        assert panel.save_step(scale_index, 'Spin a')
        assert w.scene.settings.shapes == shapes
        scene = Path(folder) / 'copies.scene.json'
        w.sandbox_scene.path = scene
        assert w.save_scene()
        w.open_scene_path(str(scene))
        assert w.scene.settings.shapes == shapes

    with check('t6-06'):
        panel.ask_item = lambda *args: ('Spin a', True)
        panel.ask_text = lambda *args: ('Scale copy', True)
        trigger(saved_menu(panel), 'Rename…')
        expected = tuple(panel.saved)
        assert 'Scale copy' in expected and 'Spin a' not in expected
        panel.ask_item = lambda *args: ('Spin and scale', True)
        panel.confirm = lambda title, message: questions.append(message) or False
        trigger(saved_menu(panel), 'Delete…')
        assert 'Delete "Spin and scale"' in questions[-1] and tuple(panel.saved) == expected
        panel.confirm = lambda title, message: questions.append(message) or True
        trigger(saved_menu(panel), 'Delete…')
        restarted = window(path)
        try:
            saved_menu(restarted.transform_panel)
            assert tuple(restarted.transform_panel.saved) == ('Scale copy',)
        finally:
            close(restarted)
    close(w)

    with check('t6-07'):
        w = window(path, q.COMPOSER)
        panel = w.transform_panel
        try:
            build_object(w)
            w.set_project(replace(w.project, notes=(Note(0., 4., 57),)))
            variable = ('transform_variable', 0, 'a')
            number_key = ('transform', 0, 1, 'x')
            slider_points = ((0., -.3, 'linear'), (4., 1., 'linear'))
            scale_points = ((0., .5, 'linear'), (4., 1., 'linear'))
            panel.variable_rows[0]['value'].automate.emit(True)
            number(panel, SCALE, 'x').automate.emit(True)
            timeline = w.composer_panel.timeline
            timeline.set_lane(variable, slider_points)
            timeline.set_lane(number_key, scale_points)
            assert panel.save_stack('Automated stack')
            w.add_object('Cube')
            w.toggle_objects('mute', 0)
            wait(45)
            before = w.project
            trigger(saved_menu(panel), 'Automated stack', 'Append to stack')
            clip = w.project.clips[w.clip_index]
            keys = (('transform_variable', 1, 'a'), ('transform', 1, 1, 'x'))
            assert [get_points(clip, key) for key in keys] == [slider_points, scale_points]
            roll_keys = [block.key for block in timeline.lane_blocks()]
            assert ('transform_variable', 1) in roll_keys and ('transform', 1, 1) in roll_keys
            project = w.output_project()
            machine = replace(w.output_settings(), sample_rate=48000, motion_time_offset=0.)
            w.seek_song(0.)
            with PlaybackCapture(w) as capture:
                try:
                    w.start_song(count_in=0)
                    assert wait_until(lambda: len(capture.blocks) >= 30, 5000)
                finally:
                    w.stop_song()
            frames = np.concatenate([frame + np.arange(len(block)) for frame, block, _, _ in capture.blocks])
            played = capture.samples()
            stable = frames >= 480  # Skip the device's startup fade.
            frames, played = frames[stable], played[stable]
            np.testing.assert_allclose(played, render_song(frames / 48000, project, machine), atol=1e-6)
            for key in keys:
                flat = replace(project, clips=(set_points(project.clips[0], key, ()),))
                assert not np.allclose(played, render_song(frames / 48000, flat, machine)), key
            assert w.undo_action.text() == 'Undo Insert saved stack'
            w.undo()
            assert w.project == before
        finally:
            close(w)

    with check('t6-09'):
        junk = b'{junk'
        path.write_bytes(junk)
        w = window(path)
        panel = w.transform_panel
        panel.warn = lambda title, message: warnings.append(message)
        try:
            build_object(w)
            menu = saved_menu(panel)
            message = menu.actions()[0]
            assert w.isVisible() and not message.isEnabled() and 'could not be read' in message.text().lower()
            panel.ask_text = lambda *args: ('Must not overwrite', True)
            count = len(warnings)
            trigger(panel.build_step_menu(0), 'Save step…')
            assert len(warnings) == count + 1 and path.read_bytes() == junk
        finally:
            close(w)

finish()
