"""Colour edits leave route warm-up and the stopped audio cache warm, without Qt."""
import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from phosphor.editor.render_cache import route_warm_key, same_signal_project
from phosphor.engine.beam_lanes import SceneColourRow
from phosphor.engine.composition import Project, Clip
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.transforms import Param, Field
from phosphor.engine import beam_lanes
from phosphor.storage.app_files import DEFAULT_PREFERENCES


def editor_method(file, cls, name, namespace):
    path = Path(__file__).resolve().parents[2] / 'phosphor/editor' / file
    tree = ast.parse(path.read_text(encoding='utf-8'))
    method = next(n for c in tree.body if isinstance(c, ast.ClassDef) and c.name == cls
                  for n in c.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


def window_method(name, namespace):
    return editor_method('qt_app.py', 'Window', name, namespace)


class RenderCacheTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(shapes=(Shape(),))
        self.changed = replace(self.settings, colour=(SceneColourRow('intensity', True, (Param(2.),)),))

    def test_sandbox_colour_and_swatches_follow_project_tempo(self):
        settings = replace(self.settings, colour=(SceneColourRow('flash_color', True,
                           (Param(30., '30+45*p'), Param(.2), Param(.6))),))
        prefs = dict(beam_intensity=4., flash_color='#ffffff')
        view = SimpleNamespace(workspace='Sandbox', scene=SimpleNamespace(settings=settings),
                               project=Project(bpm=180.), beam_preferences=lambda: prefs)
        method = window_method('beam_values', dict(COMPOSER='Composer', beam_lanes=beam_lanes, replace=replace))
        expected = beam_lanes.resolve_scene(replace(settings, tempo=180.), 1., prefs)['flash_color'][0]
        self.assertNotEqual(expected, beam_lanes.resolve_scene(settings, 1., prefs)['flash_color'][0])
        self.assertEqual(method(view, 1.)['flash_color'][0], expected)
        button = Mock()
        button.property.return_value = None
        panel = SimpleNamespace(window=view, display_seconds=1., swatches={'flash_color': button})
        swatches = editor_method('scene_colour_panel.py', 'SceneColourPanel', 'refresh_swatches',
                                dict(replace=replace, colour=beam_lanes, swatch=lambda value: value))
        swatches(panel)
        button.setProperty.assert_called_once_with('colour', expected)
        button.setIcon.assert_called_once_with(expected)

    def test_chroma_field_keeps_at_least_three_decimals(self):
        # ParamField passes the full floating range to SliderInput; its real formatter
        # must retain Chroma's small differences, without importing or launching Qt.
        root = Path(__file__).resolve().parents[2] / 'phosphor/editor'
        source = (root / 'scene_colour_panel.py').read_text(encoding='utf-8')
        self.assertIn('colour.COLOUR_RANGES[field]', source)
        self.assertIn('Field(field, label, low, low, high, curve=', source)
        field = Field('chroma', 'Chroma', 0., 0., .4)
        self.assertFalse(field.integer)
        self.assertEqual((field.low, field.high), beam_lanes.COLOUR_RANGES['chroma'])
        method = editor_method('qt_app.py', 'SliderInput', 'setValue',
                               dict(_pending_sliders={}, QSignalBlocker=lambda widget: None))
        slider = SimpleNamespace(low=field.low, high=field.high, rotation=False, integer=field.integer,
                                 curve=field.curve, slider=Mock(), entry=Mock())
        for value in (.123, .1234, .123456):
            method(slider, value)
            self.assertEqual(float(slider.entry.setText.call_args.args[0]), value)

    def test_driven_phosphor_captions_keep_names(self):
        method = editor_method('phosphor_editor.py', 'PhosphorEditor', 'set_driven',
                               dict(QSignalBlocker=lambda widget: None, swatch=lambda value: value))
        field, label, flash, afterglow = Mock(), Mock(), Mock(), Mock()
        plot = Mock(); plot.drag = None
        view = SimpleNamespace(profile=dict(afterglow_time=.5, flash_color='#ff8800', afterglow_color='#00ff00'),
                               FIELDS=(('afterglow_time', 'Afterglow decay (ms)', 1000., 1),),
                               fields={'afterglow_time': (field, 1000.)}, field_labels={'afterglow_time': label},
                               colors={'flash_color': flash, 'afterglow_color': afterglow}, plot=plot,
                               intensity=2., quality='High', name='Custom')
        method(view, dict(afterglow_time=(.2, 'Automated'), flash_color=('#123456', 'Set by scene'),
                          afterglow_color=('#abcdef', 'Automated')))
        label.setText.assert_called_with('Afterglow decay (ms) · Automated')
        flash.setText.assert_called_with('Flash colour ·\nSet by scene')
        afterglow.setText.assert_called_with('Afterglow colour ·\nAutomated')
        method(view, {})
        label.setText.assert_called_with('Afterglow decay (ms)')
        flash.setText.assert_called_with('Flash colour')
        afterglow.setText.assert_called_with('Afterglow colour')

    def test_colour_refresh_clears_stale_error_and_leaves_caption_shrinkable(self):
        method = editor_method('scene_colour_panel.py', 'SceneColourPanel', 'refresh',
                               dict(colour=beam_lanes, QSignalBlocker=lambda widget: None))
        rows = {name: SceneColourRow(name, True, tuple(Param(0.) for _ in beam_lanes.COLOUR_FIELDS[name]))
                for name in beam_lanes.COLOUR_ROWS}
        widgets = {(name, field): Mock() for name in rows for field in beam_lanes.COLOUR_FIELDS[name]}
        panel = SimpleNamespace(error=Mock(), current_row=rows.get, fields=widgets,
                                powers={name: Mock() for name in rows}, refresh_swatches=Mock())
        method(panel)
        panel.error.setText.assert_called_once_with('')
        panel.refresh_swatches.assert_called_once()
        for widget in widgets.values(): widget.caption.setMinimumWidth.assert_not_called()

    def test_hidden_appearance_defers_refresh_until_each_editor_is_visible(self):
        # Execute the display-frame's real Appearance block with widget stand-ins.
        path = Path(__file__).resolve().parents[2] / 'phosphor/editor/qt_app.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for c in tree.body if isinstance(c, ast.ClassDef) and c.name == 'Window'
                      for n in c.body if isinstance(n, ast.FunctionDef) and n.name == '_display_frame')
        def assigns(node, name):
            return isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
        start = next(i for i, n in enumerate(method.body) if assigns(n, 'appearance_key'))
        end = next(i for i, n in enumerate(method.body) if assigns(n, 'bars'))
        code = compile(ast.Module(body=method.body[start:end], type_ignores=[]), str(path), 'exec')
        side, dialog_editor = Mock(), Mock()
        side.isVisible.return_value = dialog_editor.isVisible.return_value = False
        side._beam_was_visible = dialog_editor._beam_was_visible = False
        view = SimpleNamespace(appearance_editor=side, preferences_editors=[dialog_editor],
                               preferences=dict(DEFAULT_PREFERENCES), beam_state={'beam_intensity': (2., 'scene')})
        def frame(now): exec(code, dict(self=view, now=now, AppearanceEditor=object))
        frame(0.)
        side.set_driven.assert_not_called(); dialog_editor.set_driven.assert_not_called()
        side.isVisible.return_value = True
        frame(.01)
        side.set_driven.assert_called_once(); dialog_editor.set_driven.assert_not_called()
        frame(.02)
        side.set_driven.assert_called_once()
        side.isVisible.return_value = False
        view.beam_state = {'beam_intensity': (3., 'project')}
        frame(.3)
        side.set_driven.assert_called_once()
        dialog_editor.isVisible.return_value = True
        frame(.31)
        dialog_editor.set_driven.assert_called_once()
        self.assertEqual(dialog_editor.set_driven.call_args.args[0]['beam_intensity'], (3., 'Automated'))
        side.isVisible.return_value = True
        frame(.32)
        self.assertEqual(side.set_driven.call_count, 2)

    def test_route_work_not_repeated_after_colour_edit(self):
        expensive = Mock()
        geometry = Mock()
        method = window_method('output_settings', dict(replace=replace, planned_path=expensive,
            scene_shapes=lambda settings: settings.shapes, shape_geometry=geometry, CUSTOM_OBJECT='Custom',
            planned_components=Mock()))
        view = SimpleNamespace(scene=SimpleNamespace(settings=self.settings),
            signal_preferences=dict(corner_dwell_us=0., shape_redraw_count=2, shape_redraw=True,
                                    route_mode='Off', switch_sweep_ms=0.),
            audio=SimpleNamespace(running=False, sample_rate=48000), project=Project(),
            audition_shapes=lambda: view.scene.settings.shapes)
        method(view)
        expensive.assert_called_once()
        geometry.assert_called_once()
        view.scene.settings = self.changed
        method(view)
        expensive.assert_called_once()
        geometry.assert_called_once()
        for field, value in (('drawing_hz', 30.), ('travel_speed', 3.), ('travel_mode', 'Travel'),
                             ('shapes', (Shape(),)), ('scene_stack', (object(),))):
            self.assertNotEqual(route_warm_key(self.settings, 'Off', 2),
                                route_warm_key(replace(self.settings, **{field: value}), 'Off', 2))

    def test_stopped_work_not_repeated_after_colour_edit(self):
        render = Mock(return_value=np.zeros((1920, 2)))
        method = window_method('stopped_signal', dict(np=np, render_song=render,
                                audio_clips=SimpleNamespace(media_generation=lambda: 0)))
        before = Project(clips=(Clip(0., 4., self.settings),))
        after = replace(before, clips=(replace(before.clips[0], settings=self.changed),))
        view = SimpleNamespace(playhead=0., output_project=lambda: before)
        signal = method(view, self.settings)
        view.output_project = lambda: after
        self.assertIs(method(view, self.changed), signal)
        render.assert_called_once()
        # Identity hits must not even compare project fields.
        with patch('phosphor.editor.render_cache.fields', side_effect=AssertionError):
            self.assertTrue(same_signal_project(after, after))
        self.assertTrue(same_signal_project(before, after))
        for clip in (replace(after.clips[0], start=1.), replace(after.clips[0], muted=True),
                     replace(after.clips[0], settings=replace(self.changed, drawing_gain=.3))):
            self.assertFalse(same_signal_project(before, replace(after, clips=(clip,))))
        view.output_project = lambda: replace(after, clips=(replace(after.clips[0], muted=True),))
        method(view, self.changed)
        self.assertEqual(render.call_count, 2)
        self.assertFalse(same_signal_project(before, replace(after, bpm=100.)))
        self.assertFalse(same_signal_project(before, replace(after, clips=())))


if __name__ == '__main__': unittest.main()
