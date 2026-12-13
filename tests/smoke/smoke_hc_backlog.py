import _path  # noqa: F401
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
import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMenu
from _handcheck import PlaybackCapture, click_report, render_match
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.engine.composition import render_song, song_seconds
from phosphor.engine.custom_shape import CUSTOM_OBJECT, Drawing, paths
from phosphor.engine.signal_engine import Settings, Shape, render, scene_plan
from phosphor.engine.transforms import POINTIFY, SUBDIVIDE, Param, new_transform
from phosphor.storage.examples import examples

RATE = 48000
LEFT = Qt.MouseButton.LeftButton
NO_MODS = Qt.KeyboardModifier.NoModifier


def draw_gesture(builder, points):
    pixels = [QPoint(*map(round, builder.canvas.pixel(point))) for point in points]
    QTest.mousePress(builder.view, LEFT, NO_MODS, pixels[0])
    for pixel in pixels[1:]:
        QTest.mouseMove(builder.view, pixel, 5)
    QTest.mouseRelease(builder.view, LEFT, NO_MODS, pixels[-1])


def choose_builder_menu(builder, point, caption, group=None):
    seen = []
    timer = QTimer()

    def select(menu):
        action = next((item for item in menu.actions() if item.text() == caption and item.isEnabled()), None)
        if action is not None and menu.isVisible():
            seen.append(action.text())
            QTest.mouseClick(menu, LEFT, NO_MODS, menu.actionGeometry(action).center())
        else:
            builder.context_popup.close()

    def choose():
        menu = builder.context_popup
        if menu is not None and menu.isVisible():
            if group is not None:
                submenu = next((child for child in menu.findChildren(QMenu) if child.title() == group and child.isEnabled()), None)
                if submenu is None:
                    menu.close()
                    return
                QTest.mouseMove(menu, menu.actionGeometry(submenu.menuAction()).center())

                def opened():
                    # A synthetic move doesn't open a submenu on Windows: open it from the keyboard (HF5, bl-03).
                    if not submenu.isVisible():
                        menu.setActiveAction(submenu.menuAction())
                        QTest.keyClick(menu, Qt.Key.Key_Right)
                    QTimer.singleShot(100, lambda: select(submenu))
                QTimer.singleShot(400, opened)
            else:
                select(menu)

    timer.setSingleShot(True)
    timer.timeout.connect(choose)
    timer.start(75)
    QTest.mouseClick(builder.view, Qt.MouseButton.RightButton, NO_MODS,
                     QPoint(*map(round, builder.canvas.pixel(point))))
    assert seen == [caption], (group, caption, seen)


q.configure_graphics()
app = QApplication([])
app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
with TemporaryDirectory() as folder, patch.object(q, 'PREFERENCES_PATH', Path(folder) / 'preferences.json'), \
        patch.object(q, 'write_workspace', lambda *_: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
    w.resize(1200, 800)
    w.show()
    wait(100)
    try:
        with check('bl-01'):
            w.open_builder()
            b = w.builder
            b.begin(Drawing('Pen continuity'))
            QTest.keyClick(b.view, Qt.Key.Key_N)
            assert b.tool == 'Pen'
            for point in ((-.6, 0), (0, .5), (.6, 0), (0, -.5), (-.6, 0)):
                QTest.mouseClick(b.view, LEFT, NO_MODS, QPoint(*map(round, b.canvas.pixel(point))))
            assert b.drawing.playable
            settings = Settings(shapes=(Shape(solid=CUSTOM_OBJECT, custom=b.drawing),))
            signal = render(np.arange(RATE // 2) / RATE, settings)[2]
            assert np.ptp(signal, axis=0).min() > .1
            assert max(row['ratio'] for row in click_report(signal, RATE, range(9600, 21600, 2400))) <= 1

        with check('bl-02'):
            b = w.builder
            parameter = np.linspace(0, 2 * np.pi, 80)
            for closed in (True, False):
                b.begin(Drawing('Freehand fit'))
                QTest.keyClick(b.view, Qt.Key.Key_D)
                assert b.tool == 'Freehand'
                points = (np.column_stack((.55 * np.cos(parameter), .42 * np.sin(parameter))) if closed
                          else np.column_stack((np.linspace(-.7, .7, len(parameter)), .25 * np.sin(parameter * 1.5))))
                draw_gesture(b, points)
                assert len(b.drawing.curves) == 1
                curve = b.drawing.curves[0]
                assert (curve.nodes[0] == curve.nodes[-1]) == closed
                fitted, = paths(b.drawing)
                distances = np.linalg.norm(fitted[:, None] - points[None, :], axis=2)
                assert max(distances.min(axis=0).max(), distances.min(axis=1).max()) < .08

        with check('bl-03'):
            b = w.builder
            fixture = Drawing('Square', ((0, -.5, -.5), (1, .5, -.5), (2, .5, .5), (3, -.5, .5)),
                              ((0, 1), (1, 2), (2, 3), (3, 0)))
            b.begin(fixture)
            b.set_tool('Select')
            b.ask_number = lambda *_: (.1, True)
            for rounded, title in ((True, 'Fillet corner…'), (False, 'Chamfer corner…')):
                depth = len(b.past)
                choose_builder_menu(b, (.5, -.5), title)
                assert len(b.past) == depth + 1
                assert bool(b.drawing.curves) == rounded
                b.undo()
                assert b.drawing == fixture
            nodes, edges = [], []
            for index, (x, y) in enumerate(((-.7, -.25), (-.3, .2), (.5, -.12))):
                start = index * 4
                nodes.extend((start + i, x + dx, y + dy)
                             for i, (dx, dy) in enumerate(((0., 0.), (.15, 0.), (.15, .15), (0., .15))))
                edges.extend((start + i, start + (i + 1) % 4) for i in range(4))
            fixture = Drawing('Three squares', tuple(nodes), tuple(edges))
            for group, command in (('Align', 'Left'), ('Distribute', 'Horizontally')):
                b.begin(fixture)
                b.set_tool('Select')
                b.selected_segments = frozenset(range(len(edges)))
                b.refresh()
                depth = len(b.past)
                choose_builder_menu(b, (0., -.6), command, group=group)
                assert len(b.past) == depth + 1 and b.drawing != fixture, group
                b.undo()
                assert b.drawing == fixture, group

        if w.building:
            w.builder.begin(Drawing())
            assert w.leave_builder()

        with check('bl-04'):
            w.audio.device = SimulatedDevice(RATE)
            w.audio.metronome = False
            w.warn = lambda *_: None
            file_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace('&', '') == 'File')
            menu = next(a.menu() for a in file_menu.actions() if a.text() == 'Open example')
            transients = []
            for (title, _), action in zip(examples(), menu.actions(), strict=True):
                action.trigger()
                assert w.workspace == q.COMPOSER and w.project_path is None, title
                with PlaybackCapture(w) as capture:
                    w.start_song(count_in=0)
                    machine = w.audio.parameters[0]
                    project, start = w.audio.composer
                    frames = round((float(project.seconds(project.end_beats)) - start) * RATE)
                    assert wait_until(lambda: w.audio.frames >= frames, round(frames / RATE * 1000) + 6000), (
                        title, 'playback', w.audio.error)
                    w.stop_song()
                recorded = capture.samples()[:frames]
                assert np.isfinite(recorded).all() and 0 < np.abs(recorded).max() < 1, (title, 'peak', np.abs(recorded).max())
                expected = render_song(song_seconds(project, start, np.arange(len(recorded)) / RATE),
                                       project, machine).astype(np.float32)
                # Playback intentionally applies a 5 ms fade at startup.
                ramp_frames = round(.005 * RATE)
                expected[:ramp_frames] *= np.linspace(0., 1., ramp_frames)[:, None]
                assert render_match(recorded, expected), (title, 'render delta', np.abs(recorded - expected).max())
                windows = range(RATE // 5, len(recorded) - RATE // 20, RATE // 20)
                # A cut between two unmuted clips is hard by design (the user's ruling, November 30,
                # 2026: Switch sweep applies only at muted edges), as in Two scenes at beat 16. The
                # render match above already holds there. The detector's bound comes from the 200 ms
                # before each step, which just after a cut is the other scene's signal, so skip steps
                # from 10 ms before such a cut to 250 ms after it.
                live = [clip for clip in project.clips if not clip.muted]
                cuts = [round((float(project.seconds(beat)) - start) * RATE)
                        for beat in {clip.end for clip in live} & {clip.start for clip in live}]
                rows = [row for row in click_report(recorded, RATE, windows)
                        if not any(-RATE // 100 <= row['frame'] - cut <= RATE // 4 for cut in cuts)]
                largest = max(rows, key=lambda row: row['ratio'], default={'ratio': 0., 'frame': 0})
                if largest['ratio'] > 1:
                    transients.append((title, round(largest['frame'] / RATE, 4), round(largest['ratio'], 2)))
                seen = []
                poll = QTimer(w)

                def dismiss_save():
                    dialog = app.activeModalWidget()
                    if isinstance(dialog, QFileDialog):
                        seen.append(dialog.acceptMode())
                        dialog.reject()

                poll.timeout.connect(dismiss_save)
                poll.start(20)
                try:
                    w.save_action.trigger()
                finally:
                    poll.stop()
                    poll.deleteLater()
                assert seen == [QFileDialog.AcceptMode.AcceptSave], (title, 'Save dialog', seen)
                assert w.project_path is None, title
            assert not transients, f'Click detector exceeded its bound (example, seconds, ratio): {transients}'

        with check('bl-05'):
            subdivide = new_transform(SUBDIVIDE).with_param('pieces', Param(4.))
            pointify = new_transform(POINTIFY).with_param('points', Param(24.)).with_param('glide', Param(0.))
            settings = Settings(shapes=(Shape(solid='Cube', transforms=(subdivide, pointify)),))
            spans = scene_plan(0, settings.drawing_hz, settings.shapes, settings.travel_mode, settings.travel_speed)[5]
            assert [count for _, _, count, _ in spans] == [24], spans
            drawing = render(np.arange(RATE // 10) / RATE, settings)[0]
            steps = np.linalg.norm(np.diff(drawing, axis=0), axis=1)
            holds = np.flatnonzero(steps > 1e-6)
            # One full cycle of sample plateaus should visit 24 distinct coordinates.
            assert len(holds) >= 24
            assert len(np.unique(np.round(drawing[holds[:24] + 1], 5), axis=0)) == 24

        with check('bl-07'):
            for workspace in ('Sandbox', q.COMPOSER):
                w.set_workspace(workspace)
                w.show_panel(q.PANEL_SCENE)
                w.add_object('Cube')
                w.scene_sections.setCurrentIndex(1)
                with w.undo_step('Add test variable'):
                    w.transform_panel.add_variable_button.click()
                    wait(80)
                before = w.scene.shape
                assert len(before.transform_variables) == 1, (workspace, 'variable fixture', before)
                slider = w.transform_panel.variable_rows[0]['value'].slider.slider
                slider.setFocus()
                slider.setSliderDown(True)
                for fraction in (.25, .5, .75):
                    slider.setValue(round(slider.minimum() + fraction * (slider.maximum() - slider.minimum())))
                    wait(30)
                slider.setSliderDown(False)
                wait(60)
                assert w.scene.shape.transform_variables != before.transform_variables, (workspace, 'slider did not move')
                w.undo()
                assert w.scene.shape == before, (workspace, w.scene.shape, before)
    finally:
        w.force_close = True
        w.close()
        app.processEvents()
finish()
