import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QInputDialog

from _handcheck import check, finish, wait
from dataclasses import replace
import json
import subprocess
import time

import numpy as np
import soundfile
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QMouseEvent
from PySide6.QtTest import QTest

from _handcheck import PlaybackCapture, click_report, render_match, wait_until

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    if '--paste-driver' not in sys.argv:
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
        from phosphor.audio.simulated_output import SimulatedDevice
        from phosphor.engine import audio_clips
        from phosphor.engine.composition import AudioTrack, render_song
        from phosphor.storage.project_files import PROJECT_VERSION, project_document, read_project, save_project

        rate = 48000
        view = w.composer_panel.timeline
        if '--paste-driver' in sys.argv:
            assert view.paste_tracks(), 'System clipboard did not contain tracks'
            path = Path(sys.argv[sys.argv.index('--paste-driver') + 1])
            save_project(path, w.project)
            raise SystemExit(0)

        times = np.arange(3 * rate) / rate
        paths = [root / f'tone-{i}.wav' for i in range(4)]
        signals = [.15 * np.sin(2 * np.pi * (100 + 20*i) * times) for i in range(4)]
        for path, signal in zip(paths, signals):
            soundfile.write(path, np.column_stack((signal, signal)), rate, subtype='FLOAT')
        clips = tuple(audio_clips.audio_clip_from_file(path, 0.) for path in paths)
        tracks = tuple(AudioTrack(f'Track {i + 1}') for i in range(4))
        base = replace(w.project, bpm=120., audio_tracks=tracks,
                       audio_clips=tuple(replace(clip, track=i) for i, clip in enumerate(clips)))
        settings = replace(w.output_settings(), sample_rate=rate, switch_sweep_ms=0.)
        w.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
        w.ask = lambda title, message: True
        w.confirm_project = lambda *args, **kwargs: True

        def load(project, path=None):
            w.stop_song()
            w.load_project(project, path)
            w.audio.device = SimulatedDevice(rate)
            total = sum(w.vsplit.sizes())
            w.vsplit.setSizes([total - 550, 550])
            wait(50)

        def drag(start, end, modifiers=Qt.KeyboardModifier.NoModifier):
            QTest.mousePress(view, Qt.MouseButton.LeftButton, modifiers, start)
            app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(end),
                                          QPointF(view.mapToGlobal(end)), Qt.MouseButton.NoButton,
                                          Qt.MouseButton.LeftButton, modifiers))
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, modifiers, end)
            w.commit_history()

        def clip_point(beat, track):
            row = view.track_row(track)
            return QPoint(round(view.x_of(beat)), round(row.top + row.height / 2))

        with check('aw1-01'):
            original = replace(base, audio_tracks=(tracks[0],), audio_clips=clips[:2])
            legacy = project_document(original)
            legacy['version'] = 9
            legacy['audio_clips'] = legacy.pop('audio_tracks')[0]['clips']
            path = root / 'legacy.project.json'
            path.write_text(json.dumps(legacy), encoding='utf-8')
            w.open_project_path(str(path))
            assert w.project.audio_tracks == (AudioTrack('Audio 1'),)
            expected = np.column_stack((signals[0] + signals[1], signals[0] + signals[1]))
            np.testing.assert_allclose(render_song(times, w.project, settings), expected, atol=1e-7)
            assert w.save_project()
            saved = json.loads(path.read_text(encoding='utf-8'))
            assert saved['version'] == PROJECT_VERSION and 'audio_clips' not in saved
            assert read_project(path) == w.project

        with check('aw1-02'):
            load(replace(base, audio_tracks=tracks[:2], audio_clips=clips[:1]))
            view.scroll, view.scale = 0., 40.
            drag(clip_point(1., 0), clip_point(3., 1))
            assert [(clip.track, clip.start) for clip in w.project.audio_clips] == [(1, 2.)]
            assert w.history._index == 1
            w.undo()
            drag(clip_point(1., 0), clip_point(3., 1), Qt.KeyboardModifier.AltModifier)
            assert [(clip.track, clip.start) for clip in w.project.audio_clips] == [(0, 0.), (1, 2.)]
            assert w.history._index == 1

        with check('aw1-03'):
            load(replace(base, audio_tracks=tracks[:1], audio_clips=clips[:1]))
            w.apply_signal_preferences(dict(w.signal_preferences, switch_sweep_ms=5.))
            gain = view.track_gain_rect(view.track_row(0)).center().toPoint()
            initial_history = w.history._index
            try:
                with PlaybackCapture(w) as capture:
                    w.play_button.click()
                    assert wait_until(lambda: len(capture.blocks) >= 32, 3000)
                    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=gain)
                    moments = []
                    for dy in (-12, -24, -12, -6):
                        moments.append(time.monotonic())
                        QTest.mouseMove(view, gain + QPoint(0, dy), 1)
                        wait(60)
                    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=gain + QPoint(0, -6))
                    wait(120)
                    offsets = [capture.frame_at(moment) - capture.blocks[0][0] for moment in moments]
                    results = click_report(capture.samples(), rate, offsets)
                    assert all(result['ratio'] <= 1. for result in results), results
                    assert capture.underruns == 0
                    assert w.project.audio_tracks[0].gain > 1.
                    assert w.history._index == initial_history + 1
            finally:
                w.stop_song()
            start_gain = w.project.audio_tracks[0].gain
            drag(gain, gain + QPoint(0, 25), Qt.KeyboardModifier.ShiftModifier)
            assert abs(w.project.audio_tracks[0].gain - (start_gain - .05)) < 1e-9
            accepted = []

            def type_gain():
                dialog = QApplication.activeModalWidget()
                if isinstance(dialog, QInputDialog):
                    dialog.setDoubleValue(.5)
                    accepted.append(True)
                    dialog.accept()
                elif dialog is not None:
                    dialog.reject()

            QTimer.singleShot(50, type_gain)
            QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=gain)
            assert wait_until(lambda: accepted and w.project.audio_tracks[0].gain == .5, 1000)
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=gain)
            load(replace(base, audio_tracks=tracks[:2], audio_clips=base.audio_clips[:2]))
            w.toggle_track_solo(0)
            w.toggle_audio_solo(1)
            assert [clip.muted for clip in w.output_project().audio_clips] == [False, False]
            view.mute_tracks([0], True)
            mixed = render_song(times, w.output_project(), settings)
            assert np.max(np.abs(mixed[:, 0] - signals[1])) <= 1e-7

        with check('aw1-04'):
            path = root / 'loud.wav'
            soundfile.write(path, np.column_stack((4 * signals[0], 4 * signals[0])), rate, subtype='FLOAT')
            loud = audio_clips.audio_clip_from_file(path, 0.)
            quiet = replace(clips[0], track=1)
            load(replace(base, audio_tracks=(replace(tracks[0], gain=2.), tracks[1]), audio_clips=(loud, quiet)))
            try:
                w.play_button.click()
                assert wait_until(lambda: view.track_meters and view.track_meters[0] >= 1.19, 3000)
                assert np.allclose(view.track_meters, (1.2, .15), atol=.01), view.track_meters
                assert abs(view.meter_level - 1.35) < .02, view.meter_level
            finally:
                w.stop_song()
            assert view.track_clipped == {0} and view.meter_clipped
            lamp = view.track_lamp_rect(view.track_row(0)).center().toPoint()
            out_lamp = view.clip_lamp_rect().center().toPoint()
            red = QColor(w.theme.colors['clip_red'])

            def lamp_color(point):
                shot = view.grab()
                return shot.toImage().pixelColor((point * shot.devicePixelRatio()))

            assert lamp_color(lamp) == lamp_color(out_lamp) == red
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=lamp)
            assert not view.track_clipped and view.meter_clipped and lamp_color(lamp) != red
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=out_lamp)
            assert not view.meter_clipped

        with check('aw1-05'):
            load(replace(base, audio_tracks=tracks[:1], audio_clips=clips[:1]))
            view.scroll, view.scale = 0., 40.
            expected = render_song(times, w.project, settings)
            view.build_track_menu(0).collapse.trigger()
            assert w.project.audio_tracks[0].collapsed
            np.testing.assert_array_equal(render_song(times, w.project, settings), expected)
            drag(clip_point(1., 0), clip_point(3., 0))
            assert w.project.audio_clips[0].start == 2.

        with check('aw1-06'):
            load(replace(base, audio_tracks=tracks[:2], audio_clips=base.audio_clips[:2]))
            view.select_track(1)
            view.build_track_menu(1).up.trigger()
            assert w.project.audio_tracks == (tracks[1], tracks[0])
            assert [clip.path for clip in w.project.audio_clips] == [clips[1].path, clips[0].path]

        with check('aw1-07'):
            assert QGuiApplication.platformName() == 'cocoa', 'needs native'
            copied = replace(base, audio_tracks=(replace(tracks[0], gain=.5, muted=True), tracks[1]),
                             audio_clips=(replace(clips[0], fade_in=.1, fade_out=.2,
                                                  gain_points=((0., .4, 'linear'),)),
                                          replace(clips[1], track=1, muted=True)))
            load(copied)
            view.copy_tracks([0, 1])
            result_path = root / 'clipboard.project.json'
            child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--paste-driver', str(result_path)],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                assert wait_until(lambda: child.poll() is not None, 15000), 'clipboard driver timed out'
                assert child.returncode == 0, child.communicate()[0]
                pasted = read_project(result_path)
                assert pasted.audio_tracks == copied.audio_tracks
                assert pasted.audio_clips == copied.audio_clips
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate()

        with check('aw1-09'):
            project = replace(base, audio_tracks=tracks[:2],
                              audio_clips=(clips[0], replace(clips[0], track=1), replace(clips[1], start=1., track=1)))
            path = root / 'media.project.json'
            save_project(path, project)
            moved = root / 'Moved'
            moved.mkdir()
            target = paths[0].rename(moved / paths[0].name)
            w.pick_audio_file = lambda name, folder: str(target)

            def locate(dialog):
                assert dialog.files.topLevelItemCount() == 1
                row = dialog.files.topLevelItem(0)
                assert row.text(0) == target.name and row.text(1) == '2'
                dialog.locate_button.click()
                assert dialog.files.topLevelItemCount() == 0

            w.run_dialog = locate
            w.open_project_path(str(path))
            assert [Path(clip.path).resolve() for clip in w.project.audio_clips[:2]] == [target.resolve()] * 2
            assert all(not clip.missing for clip in w.project.audio_clips)
            assert w.collect_media()
            collected = read_project(path)
            folders = {Path(clip.path).parent.resolve() for clip in collected.audio_clips}
            assert len(folders) == 1 and next(iter(folders)).parent == root.resolve()
            assert {Path(clip.path).read_bytes() for clip in collected.audio_clips} == {target.read_bytes(), paths[1].read_bytes()}

        with check('aw1-10'):
            remade = audio_clips.audio_clip_from_file(target if 'target' in locals() else paths[0], 0.)
            four = tuple(replace(track, gain=gain, muted=i == 2)
                         for i, (track, gain) in enumerate(zip(tracks, (.25, .5, .75, 1.25))))
            project = replace(base, audio_tracks=four, audio_clips=(remade, *base.audio_clips[1:]))
            load(project)
            path = root / 'four.wav'
            w.export(path=path, format='WAV', depth=32, rate=rate, range='whole')
            assert wait_until(path.is_file, 5000), 'whole-song export did not finish'
            actual, exported_rate = soundfile.read(path)
            assert exported_rate == rate
            try:
                with PlaybackCapture(w) as capture:
                    w.composer_panel.count_in.setCurrentIndex(0)
                    w.audio.metronome = False
                    w.play_button.click()
                    assert wait_until(lambda: len(capture.samples()) >= rate, 4000)
                    # Playback ramps the first 5 ms at the device, after rendering.
                    assert render_match(capture.samples()[480:rate], actual[480:rate])
            finally:
                w.stop_song()
            warnings = []
            w.warn = lambda title, text: warnings.append((title, text))
            w.track_solos = {1}
            solo = root / 'solo.wav'
            w.export(path=solo, format='WAV', depth=32, rate=rate, range='whole')
            assert warnings and warnings[0][0] == 'Solo active'
            assert wait_until(solo.is_file, 5000), 'solo export did not finish'
    finally:
        if '--paste-driver' not in sys.argv:
            QApplication.clipboard().clear()
        close_window(w)

finish()
