"""AN3: the Scene › Colour tab. In the Sandbox, switching a row on starts it from the displayed value, a Time varying
Hue turns the flash colour between two times and drives the renderer's uniforms, the power switch and the swatch are
one Undo step each (a grey keeps the Hue), an expression naming s is refused, Appearance shows "Set by scene" without
writing preferences, and opening another scene changes the uniforms. In Composer, Automate on a colour number makes a
lane in the Scene › Colour block. The video export follows a Time varying Hue. Native or --headless.
"""
import _path  # noqa: F401
import json
import os
import sys
if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PySide6.QtGui import QColor, QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.display.phosphor import hex_color
from phosphor.display.video_renderer import VideoRenderer
from phosphor.engine import beam_lanes
from phosphor.engine.beam_lanes import SceneColourRow
from phosphor.engine.composition import COMPOSER, SANDBOX, Project, Clip, Note, render_song
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.transforms import Param
from phosphor.storage.app_files import DEFAULT_PREFERENCES, scene_document

q.configure_graphics()
surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
app = QApplication([])


def close(w):
    w.history_timer.stop(); w.timer.stop(); w.force_close = True
    w.shutdown_audio(); w.release_views(); w.close()


def frame_uniforms(w):
    w.timer.start(); QTest.qWait(150); w.timer.stop()
    return dict(w.host.phosphor._uniforms)


def row(w, name):
    return next((r for r in w.scene.settings.colour if r.name == name), None)


folder = tempfile.TemporaryDirectory(); root = Path(folder.name)
with patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=SANDBOX))
    try:
        w.resize(1220, 840); w.show(); app.processEvents(); w.timer.stop()
        w.add_object('Cube'); w.commit_scene_history(force=True)
        panel = w.scene_colour_panel; h = w.scene_history
        w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentWidget(panel); app.processEvents()
        assert w.scene_sections.tabText(w.scene_sections.indexOf(panel)) == 'Colour'
        assert not panel.fields['flash_color', 'hue'].isEnabled()  # A row that is off: shown, not editable.
        preferred = w.beam_preferences()['flash_color']

        # The power switch: one Undo step; the row starts from the displayed value.
        size = h._index
        panel.powers['flash_color'].click(); w.commit_scene_history(force=True)
        assert h._index == size + 1 and h.undo_label == 'Turn on Flash colour', (h._index, size, h.undo_label)
        flash = row(w, 'flash_color'); assert flash.on and len(flash.params) == 3
        assert beam_lanes.colour_value(flash, 0., 0., w.beam_preferences()) == preferred
        assert panel.fields['flash_color', 'hue'].isEnabled()

        # Time varying Hue: the colour turns with the scene's beats; the renderer follows.
        panel.fields['flash_color', 'hue'].changed.emit(Param(200., '200 + 45*p')); w.commit_scene_history(force=True)
        assert row(w, 'flash_color').params[0].expression == '200 + 45*p'
        first, later = (w.beam_values(s)['flash_color'][0] for s in (0., 1.))
        assert first != later, (first, later)
        uniforms = frame_uniforms(w)
        shown = w.beam_state['flash_color']
        assert shown[1] == 'scene' and all(abs(a - b) <= 1/255 for a, b in zip(uniforms['fastColor'], hex_color(shown[0]))), (uniforms['fastColor'], shown)

        # An expression naming s (or x, y, z) is refused when typed; the scene keeps its expression.
        before = w.scene.settings
        panel.fields['flash_color', 'hue'].changed.emit(Param(200., '200 + 45*s'))
        assert w.scene.settings is before and panel.error.text(), panel.error.text()

        # Appearance shows the scene's value, disabled, and never writes it to the preferences.
        w.show_panel(q.PANEL_APPEARANCE)  # Appearance refreshes only while it is shown.
        w.appearance_editor.tabs.setCurrentIndex(w.appearance_editor.tabs.count() - 2)  # Decay, before Monitor.
        w.timer.start(); QTest.qWait(400); w.timer.stop()
        button = w.appearance_editor.editor.colors['flash_color']
        text = ' '.join(button.text().split())  # The caption may wrap.
        assert not button.isEnabled() and text == 'Flash colour · Set by scene', (button.isEnabled(), button.text())
        assert w.appearance_editor.values()['phosphor_custom']['flash_color'] == w.preferences['phosphor_custom']['flash_color']

        w.show_panel(q.PANEL_SCENE); w.scene_sections.setCurrentWidget(panel); app.processEvents()
        # The swatch: one Undo step; a grey keeps the row's Hue (an expression keeps its text).
        size = h._index
        panel.pick_color = lambda initial: QColor('#808080')
        panel.swatches['flash_color'].click(); w.commit_scene_history(force=True)
        greyed = row(w, 'flash_color')
        assert h._index == size + 1 and greyed.params[0].value == 200. and greyed.params[0].expression == '200 + 45*p'
        assert greyed.params[1].value < 1e-3, greyed.params

        # Undo walks back: swatch, then the expression, then the power switch.
        w.undo(); assert row(w, 'flash_color').params[1] == flash.params[1], row(w, 'flash_color')  # The chroma before the grey.
        w.undo(); w.undo(); assert row(w, 'flash_color') is None or not row(w, 'flash_color').on, w.scene.settings.colour

        # Opening another scene changes the look: one with a red flash colour row, one without.
        def scene_file(name, rows):
            path = root / f'{name}.scene.json'
            path.write_text(json.dumps(scene_document(replace(Settings(shapes=(Shape(),)), colour=rows), 'drawing', '')), encoding='utf-8')
            return path
        red = scene_file('red', (SceneColourRow('flash_color', True, (Param(29.2), Param(.257), Param(.628))),))
        plain = scene_file('plain', ())
        w.scene.mark_saved(); w.open_scene_path(str(red)); app.processEvents()
        tinted = frame_uniforms(w)['fastColor']
        w.scene.mark_saved(); w.open_scene_path(str(plain)); app.processEvents()
        untinted = frame_uniforms(w)['fastColor']
        assert tinted != untinted and not w.beam_state, (tinted, untinted, w.beam_state)
        print('sandbox: ok', flush=True)
    finally:
        close(w)

# Composer: Automate on a colour number makes a lane in the Scene › Colour block.
with patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
    try:
        w.resize(1220, 840); w.show(); app.processEvents(); w.timer.stop()
        w.add_object('Cube'); w.commit_history()
        w.scene_colour_panel.powers['intensity'].click(); w.commit_history()
        key = ('scene_colour', 'intensity', 'value')
        w.automate(key, True); w.commit_history()
        view = w.composer_panel.timeline
        assert w.automated(key) and any(b.title == 'Scene › Colour' for b in view.lane_blocks()), [b.title for b in view.lane_blocks()]
        assert w.scene_colour_panel.fields['intensity', 'value'].automated
        print('composer: ok', flush=True)
    finally:
        close(w)

# Export: a Time varying Hue makes two frames differ while the stored numbers stay the same.
preferences = dict(DEFAULT_PREFERENCES, show_grid=False, crt_scanlines=False)
settings = Settings(shapes=(Shape(spin_z=.7, rotation_x=20.),))
samples = render_song(np.arange(2 * 48000) / 48000, Project(bpm=120., notes=(Note(0., 8., 57),), clips=(Clip(0., 8., settings),)), settings)


def frames(scene, picks):
    at = lambda s: {k: v for k, (v, _) in beam_lanes.resolve_scene(scene, s, preferences).items()}
    result = {}
    with VideoRenderer(preferences, 160, 160, 30, samples, 48000, beam_at=at) as renderer:
        for k in range(max(picks) + 1):
            image = renderer.frame(k)
            if k in picks: result[k] = np.frombuffer(image.constBits(), np.uint8).reshape(160, image.bytesPerLine() // 4, 4)[:, :160, :3].copy()
    return result


static = (SceneColourRow('flash_color', True, (Param(29.2), Param(.257), Param(.628))),)
turning = (SceneColourRow('flash_color', True, (Param(29.2, '29.2 + 90*p'), Param(.257), Param(.628))),)
assert np.any(frames(replace(settings, colour=turning), (45,))[45] != frames(replace(settings, colour=static), (45,))[45]), \
    'A Time varying Hue must change the exported frames'
print('smoke_scene_colour: ok', flush=True)
