"""Audio track drop, editing, gain, clipping warning, and persistence."""
import _path
from smoke_hc_a1 import FFMPEG, RATE, application, editor, match_live, playback_export, record_paint, render
from _handcheck import EnvironmentSkip, check, click_report, finish, wait, wait_until
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
import soundfile
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QImage, QMouseEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialogButtonBox, QDoubleSpinBox, QInputDialog
from phosphor.display import theme
from phosphor.engine import audio_edit
from phosphor.storage.project_files import audio_clip_document, project_document, read_project
from phosphor.storage.app_files import atomic_json

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier


def drop(app, view, paths, point, beat=None):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    args = (Qt.DropAction.CopyAction, mime, LEFT, NONE)
    for event_type in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
        event = event_type(QPointF(point) if event_type is QDropEvent else point, *args)
        app.sendEvent(view, event)
        if not event.isAccepted():
            return False
        if event_type is QDragMoveEvent and beat is not None:
            assert view.drop_beat == beat and view.drop_track == 0
            row = view.track_row(0)
            log = record_paint(view, view.paint_audio_track)
            assert any(box.left() == view.gutter and box.top() == row.top and box.height() == row.height
                       and color.alpha() == view.metrics.drop_target_alpha for box, color in log.fills)
            x = view.x_of(beat)
            assert (QPointF(x, row.top), QPointF(x, row.top + row.height)) in log.lines
    return True


def edited(w, wav):
    assert w.add_audio_clip_files([wav], 0.)
    view = w.composer_panel.timeline
    for operation, args in (
        (audio_edit.trim_start, (.25,)), (audio_edit.trim_end, (1.75,)),
        (audio_edit.set_fades, (.08, .09)), (audio_edit.set_gain, (.8,)),
        (audio_edit.set_routing, ('x',)),
        (audio_edit.set_gain_points, (((0., .25, 'linear'), (.75, .8, 'hold')),)),
    ):
        assert view.apply_audio(operation, 0, *args)
    return w.project


def waveform(view, clip):
    rect = view.audio_rect(clip)
    image = QImage(view.width(), view.height(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    try:
        view.paint_waveform(painter, view.colors, clip, rect)
    finally:
        painter.end()
    return image


def drag(app, view, start, end, modifiers=NONE):
    QTest.mousePress(view, LEFT, modifiers, start)
    app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(end), QPointF(view.mapToGlobal(end)),
                                    Qt.MouseButton.NoButton, LEFT, modifiers))
    QTest.mouseRelease(view, LEFT, modifiers, end)


def verify_gain_after_restart():
    # Import phosphor first: it puts the local dependency folders (Windows) on sys.path (HF5, a2-06).
    code = """
import phosphor  # noqa: F401
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER
q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER, skip_recovery=True))
try:
    view = w.composer_panel.timeline
    assert view.roll_audio_gain_lane and view.audio_gain_button.isChecked()
finally:
    w.timer.stop()
    w.force_close = True
    w.shutdown_audio()
    w.release_views()
    w.close()
"""
    child = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[2],
                           capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr


app = application()
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    wav = root / 'tone.wav'
    time = np.arange(RATE) / RATE
    tone = np.column_stack((.4*np.sin(2*np.pi*173*time), .3*np.cos(2*np.pi*251*time)))
    soundfile.write(wav, tone, RATE, subtype='FLOAT')

    with check('a2-01'), editor(app) as w:
        mp3, text = root / 'second.mp3', root / 'notes.txt'
        if not FFMPEG: raise EnvironmentSkip('ffmpeg is not installed on this machine')
        subprocess.run([FFMPEG, '-v', 'error', '-i', str(wav), str(mp3)], check=True, timeout=15)
        text.write_text('not audio', encoding='utf-8')
        view = w.composer_panel.timeline
        view.scroll, view.scale = 0., 60.
        w.set_project(replace(w.project, bpm=120.))
        w.commit_history(force=True)
        previous = w.project
        row = QPoint(round(view.x_of(4.)), round(view.audio_top + 20))
        assert not drop(app, view, [text], row)
        assert not drop(app, view, [wav], QPoint(row.x(), round(view.roll_top + 40)))
        assert w.project == previous
        assert drop(app, view, [wav, mp3], row, beat=4.)
        assert [(clip.name, clip.start) for clip in w.project.audio_clips] == [(wav.name, 4.), (mp3.name, 6.)]
        assert w.history.undo_label == 'Add audio clips'
        w.undo()
        assert w.project == previous

    with check('a2-03'), editor(app) as w:
        assert w.add_audio_clip_files([wav], 2.)
        view = w.composer_panel.timeline
        view.scroll, view.scale = 0., 120.
        row = view.audio_rect(w.project.audio_clips[0]).center().y()
        at = lambda beat, pixels=0: QPoint(round(view.x_of(beat)) + pixels, round(row))

        def trim(start, end):
            previous = w.history._index
            drag(app, view, start, end)
            w.commit_history(force=True)
            assert w.history.undo_label == 'Trim audio clip' and w.history._index == previous + 1

        before = render(w, 1.)
        trim(at(2., 2), at(2.5, 2))
        trim(at(4., -2), at(3.5, -2))
        np.testing.assert_array_equal(render(w, 1.25, RATE//2), before[RATE//4:3*RATE//4])
        trim(at(2.5, 2), at(1.))
        trim(at(3.5, -2), at(6.))
        clip = w.project.audio_clips[0]
        assert (clip.start, clip.offset, clip.duration) == (2., 0., 1.)
        np.testing.assert_array_equal(render(w, 1.), before)

    with check('a2-05'), editor(app) as w:
        assert w.add_audio_clip_files([wav], 0.)
        view = w.composer_panel.timeline
        initial_menu = view.build_audio_menu(0)
        next(a for a in initial_menu.routing.actions() if a.data() == 'mono').trigger()
        before = render(w)
        assert np.any(before) and np.array_equal(before[:, 0], before[:, 1])
        view.set_playhead(1.)
        menu = view.build_audio_menu(0)
        menu.split.trigger()
        after = render(w)
        np.testing.assert_array_equal(after, before)
        assert click_report(after, RATE, [RATE//2])[0]['ratio'] <= 1.
        next(a for a in view.build_audio_menu(1).routing.actions() if a.data() == 'x').trigger()
        routed = render(w)
        assert np.any(routed[RATE//2:, 0]) and not np.any(routed[RATE//2:, 1])
        gain = next(a for a in view.build_audio_menu(1).actions() if a.text() == 'Gain…')
        seen = []

        def choose_gain():
            for dialog in app.topLevelWidgets():
                if isinstance(dialog, QInputDialog) and dialog.isVisible():
                    dialog.findChild(QDoubleSpinBox).setValue(.5)
                    seen.append(dialog.doubleValue())
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

        timer = QTimer(w)
        timer.timeout.connect(choose_gain)
        timer.start(20)
        deadline = QTimer(w)
        deadline.setSingleShot(True)
        deadline.timeout.connect(lambda: app.activeModalWidget() and app.activeModalWidget().reject())
        deadline.start(5000)
        try:
            gain.trigger()
        finally:
            timer.stop()
            deadline.stop()
        assert seen == [.5] and w.project.audio_clips[1].gain == .5
        np.testing.assert_allclose(render(w)[RATE//2:], .5*routed[RATE//2:], atol=1e-7)

    with check('a2-06'):
        with editor(app) as w:
            assert w.add_audio_clip_files([wav], 0.)
            view = w.composer_panel.timeline
            view.scroll, view.scale = 0., 180.
            view.set_audio_gain_lane(False)
            view.build_audio_lane_menu().actions()[0].trigger()
            assert view.audio_gain_button.isChecked()
            dry = render(w)
            underlying = w.project.audio_clips[0]
            total = sum(w.vsplit.sizes())
            w.vsplit.setSizes([max(0, total - 500), 500])
            wait(25)
            view.gain_strip.set_rect(view.gain_lane_rect())
            node = QPoint(round(view.x_of(.5)), round(view.gain_strip.y_of(.6)))
            QTest.mouseClick(view, LEFT, NONE, node)
            added = w.project.audio_clips[0].gain_points[1]
            assert added[0] == .25 and abs(added[1] - .6) < .05
            # AN2: Shift keeps to the direction moved first (here the gain), whatever the pointer does sideways.
            shifted = QPoint(node.x() + 4, round(view.gain_strip.y_of(.3)))
            drag(app, view, node, shifted, Qt.KeyboardModifier.ShiftModifier)
            changed = w.project.audio_clips[0].gain_points[1]
            assert changed[0] == added[0] and abs(changed[1] - .3) < .05, changed
            current = QPoint(node.x(), shifted.y())
            option = QPoint(round(view.x_of(1.)), node.y())
            drag(app, view, current, option, Qt.KeyboardModifier.ShiftModifier)  # Sideways first: time only.
            moved = w.project.audio_clips[0].gain_points[1]
            assert moved[0] == .5 and moved[1] == changed[1], moved
            assert view.set_audio_gain_points(0, ((0., .25, 'linear'), (1., .75, 'hold')))
            menu = view.build_gain_menu(0, 0)
            next(a for a in menu.actions() if a.text() == 'Hold to next').trigger()
            assert w.project.audio_clips[0].gain_points[0][2] == 'hold'
            np.testing.assert_allclose(render(w), .25*dry, atol=1e-7)
            assert waveform(view, w.project.audio_clips[0]) != waveform(view, underlying)
            w.save_preferences()
        verify_gain_after_restart()

    with check('a2-07'), editor(app) as w:
        assert w.add_audio_clip_files([wav] * 3, 0.)
        view = w.composer_panel.timeline
        w.set_project(replace(w.project, audio_clips=tuple(replace(clip, start=0., gain=2.)
                                                          for clip in w.project.audio_clips)))
        warnings = []
        original_flash = w.flash
        w.flash = lambda message: (warnings.append(message), original_flash(message))
        w.composer_panel.play.click()
        try:
            def clipped():
                w.display_frame()
                return view.meter_clipped and view.meter_level > 0.
            assert wait_until(clipped, 2000), 'the live mix meter never clipped'
            lamp = view.clip_lamp_rect()
            record = record_paint(view, view.paint_meter)
            assert (lamp, QColor(theme.for_widget(view).colors['clip_red'])) in record.fills
            for _ in range(4):
                wait(20)
                w.display_frame()
            assert sum('output clipped' in message for message in warnings) == 1
        finally:
            w.stop_song()
        QTest.mouseClick(view, LEFT, NONE, view.clip_lamp_rect().center().toPoint())
        assert not view.meter_clipped

    with check('a2-08'), editor(app) as w:
        edited(w, wav)
        samples = playback_export(w, root / 'Edited.wav')
        match_live(w, samples, 1.)

    with check('a2-09'), editor(app) as w:
        project = edited(w, wav)
        path = root / 'Edited.project.json'
        w.project_path = path
        assert w.save_project()
        w.open_project_path(str(path))
        assert w.project == project
        for version in (5, 6, 7):
            legacy = replace(project, audio_clips=(replace(project.audio_clips[0], gain_points=(),
                                                            source_duration=None),),
                             velocity=False if version == 5 else project.velocity)
            reference = project_document(legacy, root)
            reference['version'] = version
            if version == 5:
                reference.pop('velocity')
            reference.pop('audio_tracks')
            reference['audio_clips'] = [audio_clip_document(legacy.audio_clips[0], root)]
            old_path = root / f'Legacy-{version}.project.json'
            atomic_json(old_path, reference)
            migrated = read_project(old_path)
            assert migrated.audio_clips == legacy.audio_clips
            assert replace(migrated, audio_tracks=legacy.audio_tracks) == legacy
finish()
