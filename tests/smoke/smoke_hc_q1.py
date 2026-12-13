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
        from phosphor.audio.simulated_output import SimulatedDevice
        from phosphor.engine import audio_clips
        from phosphor.engine.composition import AudioTrack

        with check('q1-03'):
            rate = 48000
            path = root / 'tone.wav'
            soundfile.write(path, np.tile([.1, -.1], (rate * 3, 1)), rate)
            clip = audio_clips.audio_clip_from_file(path, 0.)
            w.audio.device = SimulatedDevice(rate)
            w.set_project(replace(w.project, audio_tracks=(AudioTrack('Lead'),), audio_clips=(clip,)))
            view = w.composer_panel.timeline
            view.scroll = 20.
            w.set_project(replace(w.project, audio_clips=(replace(clip, start=1.),)))
            wait(40)
            assert view.scroll == 20.
            view.set_audio_lane('pan')
            view.set_track_lane(0, ((.5, .25, 'linear'),))
            wait(40)
            assert w.project.audio_tracks[0].pan_points and view.scroll == 20.
            view.change_map('tempo', 2., (105.,))
            wait(40)
            assert (2., 105.) in w.project.tempo_changes and view.scroll == 20.
            try:
                w.play_button.click()
                assert wait_until(lambda: w.audio.running and view.scroll < 20., 2500)
                assert view.scroll <= view.playhead and view.x_of(view.playhead) < view.width()
            finally:
                w.stop_song()
    finally:
        close_window(w)

finish()
