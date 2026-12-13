import _path
import os
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtWidgets import QApplication, QDialog, QSpinBox
from _handcheck import check, finish
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.automation import gain_at
from phosphor.engine.composition import Clip, Note, Project, render_song
from phosphor.engine.signal_engine import Settings
from phosphor.engine.tempo_map import Meter
from phosphor.engine.track_effects import new_effect, with_lane

q.configure_graphics()
app = QApplication([])
with patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
     patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Composer'))
    w.audio.device = SimulatedDevice(48000)
    w.scene.add('Cube')
    settings = w.scene.settings
    project = Project(clips=(Clip(0., 8., settings), Clip(8., 8., settings)),
                      notes=(Note(0., 8., 60), Note(8., 8., 67)), markers=((8., 'Verse'),))

    def load(value):
        w.set_project(value)
        w.commit_history(force=True)

    try:
        w.show()
        with check('ib-03'):
            original = replace(project, tempo_changes=((16., 90.),), meter_changes=((4, 3, 4),))
            load(original)
            assert w.insert_bars(2, 5)
            assert w.project.tempo_changes == ((24., 90.),)
            assert w.project.meter_changes == ((6, 3, 4),)
            assert Meter(w.project.meter_changes).bar_start(6) == 24.
            np.testing.assert_allclose(w.project.seconds([16., 20., 24., 27.]), [8., 10., 12., 14.])
            assert {(kind, beat) for kind, _, beat, _ in w.composer_panel.timeline.flags()} >= {
                ('tempo', 24.), ('meter', 24.)}

        with check('ib-04'):
            pan = ((0., .2, 'linear'), (8., .8, 'linear'))
            mix = ((0., 0., 'linear'), (8., 1., 'linear'))
            effect = with_lane(new_effect('saturate'), 'mix', mix)
            load(replace(project, audio_tracks=(AudioTrack(pan_points=pan, effects=(effect,)),)))
            assert w.insert_bars(2, 3)
            track = w.project.audio_tracks[0]
            for before, after in ((pan, track.pan_points), (mix, dict(track.effects[0].lanes)['mix'])):
                for t in np.linspace(0., 4., 41):
                    assert abs(gain_at(before, (1., 0.), t) - gain_at(after, (1., 0.), t)) < 1e-12
                for t in np.linspace(4., 8., 41):
                    assert abs(gain_at(before, (1., 0.), 4.) - gain_at(after, (1., 0.), t)) < 1e-12
                for t in np.linspace(4., 8., 41):
                    assert abs(gain_at(before, (1., 0.), t) - gain_at(after, (1., 0.), t + 4.)) < 1e-12

        with check('ib-05'):
            load(project)
            original = w.project
            machine = replace(Settings(), sample_rate=48000)
            times = np.arange(8 * 48000) / 48000
            expected = render_song(times, original, machine)
            assert np.any(expected), 'silent baseline render'
            assert w.insert_bars(2, 3) and w.delete_bars(3, 2)
            assert w.project == original, 'project differs after deleting the gap'
            np.testing.assert_array_equal(render_song(times, w.project, machine), expected)
            notices = []
            w.flash = notices.append
            assert not w.delete_bars(1, 4)
            assert notices and 'clip' in notices[-1].lower(), notices
            assert w.project == original

        with check('ib-06'):
            load(project)
            original = w.project
            view = w.composer_panel.timeline

            def accept(dialog):
                assert dialog.findChild(QSpinBox, 'bars_bar').value() == 3
                dialog.findChild(QSpinBox, 'bars_count').setValue(2)
                return QDialog.DialogCode.Accepted

            w.run_dialog = accept
            for operation in ('Insert', 'Delete'):
                menu = view.build_ruler_menu(8.)
                action = next(a for a in menu.actions() if a.text() == operation + ' bars…')
                action.trigger()
                assert w.history.undo_label == operation + ' 2 bars'
                w.undo()
                assert w.project == original
                w.seek_song(0.)
                w.start_song(count_in=0)
                try:
                    assert w.audio.running and w.audio.composer is not None
                    notices = []
                    w.flash = notices.append
                    action.trigger()
                    assert notices and 'Stop playback' in notices[-1]
                    assert w.project == original
                finally:
                    w.stop_song()
                    menu.deleteLater()
    finally:
        w.force_close = True
        w.shutdown_audio()
        w.close()
        app.processEvents()
finish()
