import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait
from dataclasses import replace

import numpy as np
import soundfile
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from _handcheck import wait_until

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    os.environ['PHOSPHOR_USER_DIR'] = folder
    from phosphor.editor import qt_app as q

    q.configure_graphics()
    app = QApplication([])

    def open_window(workspace='Composer'):
        window = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
        window.resize(1100, 760)
        window.show()
        wait(70)
        return window

    def close_window(window):
        window.history_timer.stop()
        window.timer.stop()
        window.shutdown_audio()
        window.force_close = True
        window.close()
        wait(30)

    w = open_window()
    try:
        from phosphor.engine import audio_clips, audio_tracks
        from phosphor.engine.composition import AudioTrack, export_song, render_song
        from phosphor.engine.track_mix import to_lane
        from phosphor.editor.composer_view import track_value

        rate = 48000
        path = root / 'tone.wav'
        mono = .3 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
        mono[-1] = .3
        soundfile.write(path, np.column_stack((mono, mono)), rate, subtype='FLOAT')
        clip = audio_clips.audio_clip_from_file(path, 0.)
        base = AudioTrack('Lead')
        scene = replace(w.project.clips[0], length=4.)
        project = replace(w.project, bpm=120., clips=(scene,), audio_tracks=(base,), audio_clips=(clip,))
        settings = replace(w.output_settings(), sample_rate=rate)
        times = np.arange(rate) / rate
        view = w.composer_panel.timeline

        def render(track):
            return render_song(times, replace(project, audio_tracks=(track,)), settings)

        with check('aw2-01'):
            centered = render(base)
            for pan, attenuated in ((1., 0), (-1., 1)):
                result = render(replace(base, pan=pan))
                np.testing.assert_array_equal(result[:, 1 - attenuated], centered[:, 1 - attenuated])
                assert np.max(np.abs(result[:, attenuated])) < .01
                assert np.all(np.linalg.norm(result, axis=1) <= np.linalg.norm(centered, axis=1))
            w.load_project(project, None)
            center = view.track_pan_rect(view.track_row(0)).center().toPoint()
            for dy in (-20, 40, -20):
                before = w.project.audio_tracks[0].pan
                target = center + QPoint(0, dy)
                QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
                QTest.mouseMove(view, target, 20)
                QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=target)
                assert (w.project.audio_tracks[0].pan - before) * dy < 0
            for value in (-1., 0., 1.):
                entered = []

                def type_pan():
                    dialog = QApplication.activeModalWidget()
                    if isinstance(dialog, QInputDialog):
                        dialog.setDoubleValue(value)
                        entered.append(value)
                        dialog.accept()
                    elif dialog is not None:
                        dialog.reject()

                QTimer.singleShot(50, type_pan)
                QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=center)
                assert wait_until(lambda: entered and w.project.audio_tracks[0].pan == value, 1000)
                QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=center)

        with check('aw2-04'):
            result = render(replace(base, pan_points=((.1, 0., 'linear'), (.9, 1., 'linear'))))
            assert np.max(np.abs(result[:2400, 1])) < .01 and np.max(np.abs(result[:2400, 0])) > .25
            assert np.max(np.abs(result[-2400:, 0])) < .01 and np.max(np.abs(result[-2400:, 1])) > .25
            track = replace(base, pan_points=((.1, 0., 'linear'), (.9, 1., 'linear')))
            w.load_project(replace(project, audio_tracks=(track,)), None)
            view.set_audio_lane('pan')
            menu = view.build_track_lane_menu(0, 0)
            next(action for action in menu.actions() if action.text() == 'Hold to next').trigger()
            assert w.project.audio_tracks[0].pan_points[0][2] == 'hold'
            assert np.max(np.abs(render(w.project.audio_tracks[0])[16000:21000, 1])) < .01

        with check('aw2-05'):
            track = replace(base, phase_points=((0., to_lane('phase', 90.), 'linear'),
                                                (.5, to_lane('phase', -90.), 'linear')))
            w.load_project(replace(project, audio_tracks=(track,)), None)
            true = render(track)
            view.build_track_menu(0).phase.modes['delay'].trigger()
            delayed = w.project.audio_tracks[0]
            assert delayed.phase_mode == 'delay' and delayed.phase_points == track.phase_points
            assert track_value(delayed, 'phase', 0.) == 10.
            assert not np.array_equal(true, render(delayed))
            assert not np.array_equal(render(delayed), render(replace(delayed, phase_points=())))
            view.build_track_menu(0).phase.modes['true'].trigger()
            np.testing.assert_array_equal(render(w.project.audio_tracks[0]), true)

        with check('aw2-06'):
            track = replace(base, pan=-.4, phase_mode='delay', phase=27., delay_ms=5.,
                            pan_points=((.2, .5, 'linear'),), phase_points=((.3, .75, 'linear'),))
            w.load_project(replace(project, audio_tracks=(track,)), None)
            view.copy_tracks([0])
            assert view.paste_tracks()
            view.duplicate_tracks([0])
            assert len(w.project.audio_tracks) == 3
            assert all(replace(copy, name=track.name) == track for copy in w.project.audio_tracks)
            edits = (
                (audio_tracks.set_pan, ([0], .6)),
                (audio_tracks.set_phase, ([0], -30.)),
                (audio_tracks.set_delay, ([0], -8.)),
                (audio_tracks.set_phase_mode, ([0], 'true')),
                (audio_tracks.set_lane, (0, 'pan', ((.4, .8, 'hold'),))),
                (audio_tracks.set_lane, (0, 'phase', ((.7, .2, 'linear'),))),
            )
            for operation, arguments in edits:
                w.load_project(replace(project, audio_tracks=(track,)), None)
                assert view.apply_tracks(operation, *arguments)
                w.commit_history(force=True)
                edited = w.project.audio_tracks[0]
                assert edited != track and w.history._index == 1, (operation.__name__, edited, w.history._index)
                w.undo()
                assert w.project.audio_tracks == (track,)
                w.redo()
                assert w.project.audio_tracks == (edited,)

        with check('aw2-07'):
            delayed = replace(project, audio_tracks=(replace(base, phase_mode='delay', delay_ms=20.),),
                              audio_clips=(replace(clip, start=2.),))
            output = root / 'delay.wav'
            export_song(output, delayed, settings, format='WAV', depth=32)
            samples, sample_rate = soundfile.read(output)
            end = round(float(delayed.seconds(delayed.end_beats)) * rate)
            assert sample_rate == rate and len(samples) == end + 960
            assert np.max(np.abs(samples[end:])) > .25
            np.testing.assert_allclose(samples[rate+960:2*rate+960, 1], mono, atol=1e-6)
    finally:
        QApplication.clipboard().clear()
        close_window(w)

finish()
