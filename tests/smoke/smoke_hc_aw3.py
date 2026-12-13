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
from PySide6.QtCore import QModelIndex, QPoint
from PySide6.QtGui import QGuiApplication

from _handcheck import bring_to_front, native_drag, to_screen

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
        from phosphor.engine import audio_clips
        from phosphor.engine.composition import AudioTrack, export_song, render_song
        from phosphor.engine.track_effects import EFFECTS, new_effect, to_lane

        rate = 48000
        path = root / 'tone.wav'
        tone = .3 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
        soundfile.write(path, np.column_stack((tone, tone)), rate, subtype='FLOAT')
        clip = audio_clips.audio_clip_from_file(path, 0.)
        base = AudioTrack('Lead')
        scene = replace(w.project.clips[0], length=4.)
        project = replace(w.project, bpm=120., clips=(scene,), audio_tracks=(base,), audio_clips=(clip,))
        settings = replace(w.output_settings(), sample_rate=rate)
        view, fx = w.composer_panel.timeline, w.effects_panel
        cutoff = new_effect('filter')
        delay = replace(new_effect('delay'), values=(('time', 500.), ('feedback', .5), ('mix', .6)))

        def load(track):
            w.load_project(replace(project, audio_tracks=(track,)), None)
            if not fx.isVisible():
                w.bar_buttons[q.EFFECTS].click()
            fx.set_track(0)
            wait(60)

        def render(track):
            return render_song(np.arange(rate) / rate, replace(project, audio_tracks=(track,)), settings)

        with check('aw3-06'):
            load(replace(base, effects=(cutoff,)))
            dry = render(base)
            assert not np.array_equal(dry, render(w.project.audio_tracks[0]))
            fx.chain.item(0).setCheckState(q.Qt.CheckState.Unchecked)
            np.testing.assert_array_equal(dry, render(w.project.audio_tracks[0]))
            fx.chain.item(0).setCheckState(q.Qt.CheckState.Checked)
            fx.bypass.click()
            np.testing.assert_array_equal(dry, render(w.project.audio_tracks[0]))
            load(replace(base, effects=(cutoff, delay)))
            cocoa = QGuiApplication.platformName() == 'cocoa'
            if cocoa:
                bring_to_front(w)
                chain = fx.chain
                viewport = chain.viewport()
                first, last = (chain.visualItemRect(chain.item(i)) for i in (0, 1))
                start = first.center()
                end = QPoint(start.x(), min(last.bottom() + 5, viewport.height() - 2))
                assert end.y() > last.bottom() and viewport.rect().contains(start)
                native_drag((to_screen(viewport, start), to_screen(viewport, end)))
            else:
                assert fx.chain.model().moveRow(QModelIndex(), 0, QModelIndex(), 2)
            wait(60)
            assert [effect.kind for effect in w.project.audio_tracks[0].effects] == ['delay', 'filter']
            assert w.history._index == 1
            assert cocoa, 'needs native: effect-list pointer drag'

        with check('aw3-07'):
            field = next(field for field in EFFECTS['filter'].fields if field.name == 'cutoff')
            nodes = ((0., to_lane(field, 100.), 'linear'), (.5, to_lane(field, 1500.), 'linear'))
            automated = replace(cutoff, lanes=(('cutoff', nodes),))
            load(replace(base, effects=(automated, delay)))
            fx.rows['cutoff'].lane.click()
            assert view.lane_for(0) == ('fx', 0, 'cutoff')
            row = fx.rows['cutoff']
            assert not row.slider.isEnabled() and row.lane.text() == 'Lane ~'
            affected = render(replace(base, effects=(automated,)))
            dry = render(base)
            assert np.std(affected[:2400]) < .8 * np.std(dry[:2400])
            assert np.std(affected[-2400:]) > .9 * np.std(dry[-2400:])
            choices = view.build_track_menu(0).lane_menu.effect_actions
            assert {(0, 'cutoff'), (0, 'resonance'), (1, 'time'), (1, 'feedback'), (1, 'mix')} <= set(choices)

        with check('aw3-08'):
            track = replace(base, effects=(delay, cutoff), effects_bypass=True)
            load(track)
            view.copy_tracks([0])
            assert view.paste_tracks()
            view.duplicate_tracks([0])
            assert len(w.project.audio_tracks) == 3
            assert all(replace(copy, name=base.name) == track for copy in w.project.audio_tracks)
            editable = replace(track, effects_bypass=False)
            edits = (
                lambda: fx.add_effect('compressor'),
                lambda: fx.rows['time'].spin.setValue(320.),
                lambda: fx.chain.item(0).setCheckState(q.Qt.CheckState.Unchecked),
                fx.bypass.click,
                fx.down.click,
                fx.remove.click,
            )
            for change in edits:
                load(editable)
                fx.chain.setCurrentRow(0)
                change()
                w.commit_history()
                edited = w.project.audio_tracks[0]
                assert edited != editable and w.history._index == 1
                w.undo()
                assert w.project.audio_tracks == (editable,)
                w.redo()
                assert w.project.audio_tracks == (edited,)
            delayed = replace(project, audio_tracks=(replace(base, effects=(delay,)),),
                              audio_clips=(replace(clip, start=2.),))
            output = root / 'echo.wav'
            export_song(output, delayed, settings, format='WAV', depth=32)
            samples, sample_rate = soundfile.read(output)
            end = round(float(delayed.seconds(delayed.end_beats)) * rate)
            assert sample_rate == rate and len(samples) >= end + rate // 2
            assert np.max(np.abs(samples[end:end + rate // 4])) > .02
            assert np.max(np.abs(samples[end + rate // 2:end + 3 * rate // 4])) > .01
    finally:
        QApplication.clipboard().clear()
        close_window(w)

finish()
