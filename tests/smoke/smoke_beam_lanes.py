"""AN3: beam automation. Project lanes drive the renderer's uniforms at two song times; the video export follows a
decay-colour lane and a hue function (two frames differ with unchanged stops). Native or --headless.
"""
import _path  # noqa: F401
import os
import sys
if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.display.phosphor import hex_color, phosphor_profile
from phosphor.display.crt_theme import PALETTES
from phosphor.display.video_renderer import VideoRenderer
from phosphor.engine import beam_lanes
from phosphor.engine.beam_lanes import BeamLane
from phosphor.engine.composition import COMPOSER, Project, Clip, Note, render_song
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.storage.app_files import DEFAULT_PREFERENCES

q.configure_graphics()
surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
app = QApplication([])


def close(w):
    w.history_timer.stop(); w.timer.stop(); w.force_close = True
    w.shutdown_audio(); w.release_views(); w.close()


def frame_uniforms(w):
    """Let the window draw a few frames, then read what it handed the phosphor layer."""
    w.timer.start(); QTest.qWait(120); w.timer.stop()
    return dict(w.host.phosphor._uniforms)


def close_to(rgb, color, tolerance=1/255):
    return all(abs(a - b) <= tolerance for a, b in zip(rgb, hex_color(color)))


# 1. Project lanes drive the uniforms: flash colour red at beat 0 to blue at beat 8; intensity 2 → 20.
with patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
    try:
        w.resize(1220, 840); w.show(); app.processEvents(); w.timer.stop()
        assert w.host.phosphor is not None and w.preferences['phosphor'] != 'Off'
        beam = (('flash_color', BeamLane(((0., '#ff0000', 'linear'), (8., '#0000ff', 'linear')))),
                ('intensity', BeamLane(((0., 2., 'linear'), (8., 20., 'linear')))))
        w.set_project(replace(w.project, bpm=120., beam=beam)); w.commit_history()
        seen = []
        for beat in (0., 8.):
            w.seek_song(float(w.project.seconds(beat))); app.processEvents()
            uniforms = frame_uniforms(w)
            seen.append((uniforms['fastColor'], uniforms['exposure']))
            assert w.beam_state['flash_color'][1] == 'project'
        assert close_to(seen[0][0], '#ff0000') and close_to(seen[1][0], '#0000ff'), seen
        assert abs(seen[1][1] / seen[0][1] - 10.) < 1e-6, seen  # Exposure follows the absolute intensity.
        # Without lanes the preferences apply again, exactly.
        w.set_project(replace(w.project, beam=())); w.commit_history()
        uniforms = frame_uniforms(w); profile = phosphor_profile(w.preferences['phosphor'], PALETTES[w.preferences['palette']]['trace'],
                                                                    w.preferences['phosphor_custom'])
        assert close_to(uniforms['fastColor'], profile['flash_color']) and not w.beam_state, (uniforms['fastColor'], w.beam_state)
        print('project lanes: ok', flush=True)
    finally:
        close(w)

# 2. Export: a decay-colour lane and a hue function change the exported frames.
preferences = dict(DEFAULT_PREFERENCES, show_grid=False, crt_scanlines=False)
settings = Settings(shapes=(Shape(spin_z=.7, rotation_x=20.),))
song = Project(bpm=120., notes=(Note(0., 8., 57),), clips=(Clip(0., 8., settings),))
samples = render_song(np.arange(2 * 48000) / 48000, song, settings)


def frames(beam_at, picks):
    result = {}
    with VideoRenderer(preferences, 160, 160, 30, samples, 48000, beam_at=beam_at) as renderer:
        for k in range(max(picks) + 1):
            image = renderer.frame(k)
            if k in picks:
                result[k] = np.frombuffer(image.constBits(), np.uint8).reshape(160, image.bytesPerLine() // 4, 4)[:, :160, :3].copy()
    return result


def at(project):
    return lambda s: {k: v for k, (v, _) in beam_lanes.resolve(project, float(project.beats(s)), preferences).items()}


plain = frames(None, (5, 45))
decay = replace(song, beam=(('decay_color', BeamLane(((0., '#ff0000', 'hold'), (1., '#0000ff', 'hold')))),))
lanes = frames(at(decay), (5, 45))
assert np.any(lanes[45] != plain[45]), 'A decay colour lane must change the exported picture'
hue = replace(song, beam=(('flash_color', BeamLane(((0., '#ff4040', 'linear'),), {'h': 'h + 90*p'})),))
turned = frames(at(hue), (5, 45))
still = frames(at(replace(hue, beam=(('flash_color', BeamLane(((0., '#ff4040', 'linear'),))),))), (5, 45))
assert np.any(turned[45] != still[45]), 'A hue function must change the frames while the stops stay the same'
print('smoke_beam_lanes: ok', flush=True)
