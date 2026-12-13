"""Hand checks for AN3 (beam automation) not asserted by smoke_beam_lanes and smoke_scene_colour.

an3-01 the Beam menu, a blend without a grey midpoint, a rising Intensity; an3-02 power off, a 280 px panel, two clips'
looks; an3-03 the full-screen bar's Automated control; an3-04 the window's video export receives the lanes;
an3-05 a curved Pan segment is heard as drawn.
"""
import _path  # noqa: F401
import colorsys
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
import soundfile
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from _handcheck import check, finish, on_primary_screen, wait
from phosphor.display.crt_theme import PALETTES
from phosphor.display.phosphor import hex_color, phosphor_profile
from phosphor.editor import composer_view as cv
from phosphor.editor import qt_app as q
from phosphor.editor.lane_strip import LaneItem, segment_samples
from phosphor.engine import audio_clips, beam_lanes
from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.beam_lanes import BeamLane, SceneColourRow
from phosphor.engine.composition import COMPOSER, SANDBOX, Clip, Note, Project, render_song
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.transforms import Param

q.configure_graphics()
surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
app = QApplication([])
RATE = 48000


def frame_uniforms(w):
    w.timer.start(); wait(120); w.timer.stop()
    return dict(w.host.phosphor._uniforms)


def close_to(rgb, colour, tolerance=1/255):
    return all(abs(a - b) <= tolerance for a, b in zip(rgb, hex_color(colour)))


def saturation(colour):
    return colorsys.rgb_to_hsv(*hex_color(colour)[:3])[1]


def move(view, target):
    app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(target), QPointF(view.mapToGlobal(target)),
                                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))


def visit(item, found):
    found.append(item)
    for child in item.children():
        visit(child, found)
    if hasattr(item, 'childItems'):
        for child in item.childItems():
            visit(child, found)
    return found


with tempfile.TemporaryDirectory() as folder, \
        patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), \
        patch.object(q.Window, 'remember_file', lambda *args: None):
    root = Path(folder)
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
    w.remember_workspace = w.remember_recent = False
    try:
        on_primary_screen(w)
        w.resize(1220, 840); w.show(); wait(150); w.timer.stop()
        view = w.composer_panel.timeline
        prefs = w.beam_preferences()

        with check('an3-01'):
            w.set_project(Project(bpm=120., notes=(Note(0., 8., 57),), clips=(Clip(0., 8., Settings(shapes=(Shape(),))),)))
            w.select_clip(0); w.commit_history(); wait(30)
            menu = view.build_automate_menu(w.project.clips[0])
            beam = next(a.menu() for a in menu.actions() if a.menu() is not None and a.text() == 'Beam')
            flash = next(a for a in beam.actions() if a.data() == ('beam', 'flash_color'))
            flash.trigger(); w.commit_history(); wait(30)
            assert 'flash_color' in dict(w.project.beam), w.project.beam
            # A second stop in another colour. The plan blends in OKLab (automation-and-beam.md: "no muddy RGB
            # midpoint"): every midpoint is beam_lanes.blend's OKLab average, and the blend moves smoothly (no jump
            # between neighbouring beats). Stops that are not exact opposites (red to blue, yellow to blue) keep their
            # chroma: OKLCh chroma >= 0.04 (a neutral grey is 0; about 0.02 is the least a person sees). Exactly
            # opposite stops (green to magenta, red to cyan) pass near grey by design: the user's decision of
            # December 2, 2026 ("Keep, reword check"; automation-and-beam.md, User decisions). Their chroma is
            # printed, not judged.
            chroma = {}
            opposite = {('#00ff00', '#ff00ff'), ('#ff0000', '#00ffff')}
            for a_hex, b_hex in (('#ff0000', '#0000ff'), ('#ffff00', '#0000ff'), ('#00ff00', '#ff00ff'),
                                 ('#ff0000', '#00ffff')):
                stops = BeamLane(((0., a_hex, 'linear'), (8., b_hex, 'linear')))
                view.set_beam_lane(('beam', 'flash_color'), stops); w.commit_history()
                middle = beam_lanes.resolve(w.project, 4., prefs)['flash_color'][0]
                rgb = (np.array(hex_color(a_hex)[:3]) + np.array(hex_color(b_hex)[:3])) / 2
                ours = float(beam_lanes.oklab_to_oklch(beam_lanes.srgb_to_oklab(np.array(hex_color(middle)[:3])))[1])
                theirs = float(beam_lanes.oklab_to_oklch(beam_lanes.srgb_to_oklab(rgb))[1])
                chroma[f'{a_hex}-{b_hex}'] = dict(midpoint=middle, chroma=round(ours, 4), rgb_chroma=round(theirs, 4),
                                                  judged=(a_hex, b_hex) not in opposite)
                expected = beam_lanes.blend(a_hex, b_hex, np.array(.5))
                assert middle == str(expected), (middle, expected)
                track = [beam_lanes.resolve(w.project, b, prefs)['flash_color'][0] for b in np.linspace(0., 8., 65)]
                labs = beam_lanes.srgb_to_oklab(np.array([hex_color(c)[:3] for c in track]))
                assert float(np.max(np.linalg.norm(np.diff(labs, axis=0), axis=1))) < .05, (a_hex, b_hex, track)
            # Intensity with two nodes brightens over the song, and so does the exposure the renderer gets.
            view.set_beam_lane(('beam', 'intensity'), BeamLane(((0., 2., 'linear'), (8., 20., 'linear'))))
            w.commit_history()
            values = [beam_lanes.resolve(w.project, b, prefs)['beam_intensity'][0] for b in (0., 2., 4., 6., 8.)]
            assert all(a < b for a, b in zip(values, values[1:])), values
            exposure = []
            for b in (1., 7.):
                w.seek_song(float(w.project.seconds(b))); exposure.append(frame_uniforms(w)['exposure'])
            assert exposure[1] > exposure[0], exposure
            print(f'an3-01 midpoints {chroma}, intensity {values}', flush=True)
            grey = {pair: row for pair, row in chroma.items() if row['judged'] and row['chroma'] < .04}
            assert not grey, ('grey midpoints', grey)

        with check('an3-03'):
            w.seek_song(float(w.project.seconds(2.)))
            w.start_song(); wait(400)  # The lanes play.
            w.set_immersive(True); wait(400); w.tick(); wait(50)
            bar = w.fullscreen_bar
            items = visit(bar.item, [])
            row = next((o for o in items if o.metaObject().indexOfProperty('pref') >= 0
                        and o.property('pref') == 'flash_color'), None)
            assert row is not None, 'no Flash colour control on the bar'
            assert row.property('automation') == 'Automated', row.property('automation')
            loader = next(o for o in visit(row, []) if o.metaObject().className().startswith('QQuickLoader'))
            assert not loader.property('enabled'), 'the automated control must be disabled'
            w.set_immersive(False); wait(300); w.stop_song() if hasattr(w, 'stop_song') else w.audio.stop()

        with check('an3-04'):
            jobs = []

            class Dialog:
                class Value:
                    def __init__(self, value): self.value = value
                    def currentData(self): return self.value
                    def currentText(self): return str(self.value)
                    def currentIndex(self): return 0
                def __init__(self, *args): pass
                def exec(self): return q.QDialog.DialogCode.Accepted
                resolution = Value((160, 160)); fps = Value(30); container = Value(0); encoder = Value('libx264')

            from phosphor.editor import video_export
            with patch.object(video_export, 'VideoExportDialog', Dialog), \
                    patch.object(q, 'QFileDialog', SimpleNamespace(getSaveFileName=lambda *a, **k: (str(root/'out.mp4'), ''))), \
                    patch.object(video_export, 'VideoExportJob',
                                 lambda *args, **kwargs: jobs.append(kwargs) or SimpleNamespace(closed=True)):
                w.export_video()
            w.exporting = False  # The stand-in job never runs, so nothing finishes it.
            assert jobs and jobs[0]['beam_at'] is not None, 'the export must receive the beam lanes'
            at = jobs[0]['beam_at']
            for beat in (0., 8.):
                expected = {k: v for k, (v, _) in beam_lanes.resolve(w.project, beat, prefs).items()}
                assert at(float(w.project.seconds(beat))) == expected, (beat, at(float(w.project.seconds(beat))), expected)
            assert at(0.)['flash_color'] != at(float(w.project.seconds(8.)))['flash_color']

        with check('an3-02'):
            w.set_project(replace(w.project, beam=())); w.commit_history()
            w.set_workspace(SANDBOX); w.add_object('Cube'); w.commit_scene_history(force=True)
            panel = w.scene_colour_panel
            w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentWidget(panel); wait(50)
            appearance = frame_uniforms(w)['fastColor']
            panel.powers['flash_color'].click(); w.commit_scene_history(force=True)
            panel.fields['flash_color', 'hue'].changed.emit(Param(200., '200 + 45*p')); w.commit_scene_history(force=True)
            assert not close_to(frame_uniforms(w)['fastColor'], '#%02x%02x%02x' % tuple(round(255*c) for c in appearance[:3]))
            panel.powers['flash_color'].click(); w.commit_scene_history(force=True)
            restored = frame_uniforms(w)['fastColor']
            assert all(abs(a - b) <= 1/255 for a, b in zip(restored, appearance)), (restored, appearance)
            # The tab fits a 280 px panel: no sideways scroll, every control inside the panel's width.
            w.resize(1000, 700); w.set_panel_width(280); wait(80)
            area = w.panels[q.PANEL_SCENE]
            assert w.splitter.sizes()[1] <= 300, w.splitter.sizes()
            assert area.horizontalScrollBar().maximum() == 0
            viewport = area.viewport()
            outside = [type(c).__name__ + ':' + (c.objectName() or getattr(c, 'text', lambda: '')())
                       for c in panel.findChildren(QWidget) if c.isVisible()
                       and not (0 <= c.mapTo(viewport, QPoint(0, 0)).x() and
                                c.mapTo(viewport, QPoint(c.width(), 0)).x() <= viewport.width())]
            assert not outside, outside
            # Composer: two clips with different scene colours switch look at the boundary.
            red = (SceneColourRow('flash_color', True, (Param(0.), Param(.25), Param(.6))),)
            blue = (SceneColourRow('flash_color', True, (Param(240.), Param(.25), Param(.6))),)
            w.set_workspace(COMPOSER)
            w.set_project(Project(bpm=120., notes=(Note(0., 16., 57),),
                                  clips=(Clip(0., 8., Settings(shapes=(Shape(),), colour=red)),
                                         Clip(8., 8., Settings(shapes=(Shape(),), colour=blue)))))
            w.commit_history()
            looks = []
            for beat in (7.9, 8.1):
                w.seek_song(float(w.project.seconds(beat))); looks.append(frame_uniforms(w)['fastColor'])
            assert looks[0] != looks[1] and looks[0][0] > looks[0][2] and looks[1][2] > looks[1][0], looks

        with check('an3-05'):
            path = root / 'level.wav'
            soundfile.write(path, np.full((3 * RATE, 2), .5), RATE, subtype='FLOAT')
            pan = ((0., .5, 'linear'), (2., 1., 'linear'))  # Lane value .5 is centre, 1 is pan +1 (X only).
            clip = audio_clips.audio_clip_from_file(path, 0.)
            w.set_project(Project(bpm=120., notes=(), clips=(Clip(0., 8., Settings(shapes=())),),
                                  audio_tracks=(AudioTrack('Lead', pan_points=pan),), audio_clips=(clip,)))
            w.commit_history(); wait(30)
            view.set_roll(cv.TRANSFORM_ROLL); view.set_audio_lane('pan'); view.scale, view.scroll = 40., 0.; wait(30)
            menu = view.build_track_lane_menu(0, 0)
            next(a for a in menu.actions() if a.text() == 'Curve to next').trigger(); w.commit_history(); wait(30)
            ref = ('track-lane', 0, 'pan')
            points = w.project.audio_tracks[0].pan_points
            assert points[0][2] == 'curve' and len(points[0]) == 5, points
            view.node_selection = (ref, {0}); view.focus_kind = 'nodes'
            view.gain_strip.set_rect(view.gain_lane_rect(0))
            handles = list(view.curve_handles(ref, view.gain_strip.rect, points))
            assert handles, 'no handles on the curved segment'
            index, which, spot = handles[0]
            start = spot.toPoint(); target = QPoint(start.x(), round(view.gain_strip.y_of(.95)))
            QTest.qWait(QApplication.doubleClickInterval() + 30)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
            move(view, QPoint(start.x(), (start.y() + target.y()) // 2)); move(view, target)
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, target); wait(30)
            w.commit_history()
            points = w.project.audio_tracks[0].pan_points
            assert points[0][2] == 'curve' and abs(points[0][3] - .95) < .05, points
            # Heard as drawn: the pan the render applies equals the drawn Bézier at every sample.
            machine = replace(w.output_settings(), sample_rate=RATE)
            times = np.arange(2 * RATE) / RATE
            song = render_song(times, w.project, machine)
            assert np.allclose(song[:, 1], .5, atol=1e-6), 'Y must stay full while the pan is to X'
            heard = 1. - (2 / np.pi) * np.arcsin(np.clip(song[:, 0] / .5, -1., 1.))
            a, b = points
            item = LaneItem(a[0], a[1], curve=True, c1=a[3], c2=a[4]); following = LaneItem(b[0], b[1])
            drawn_t, drawn_v = np.array(segment_samples(item, following, steps=400)).T
            drawn = np.interp(times, drawn_t, 2 * drawn_v - 1)
            error = float(np.max(np.abs(heard - drawn)[RATE // 100:-RATE // 100]))
            assert error < 2e-3, error
            print(f'an3-05 pan heard against drawn: max error {error:.2e}', flush=True)
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
