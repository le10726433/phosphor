"""Script integration: routing, automation, replacement and persistence without Qt."""
from dataclasses import replace
import json
import math
import unittest
from unittest.mock import patch
from unittest.mock import Mock
from pathlib import Path
from types import SimpleNamespace
import ast

import numpy as np
from phosphor.engine import script_object as script, signal_engine as engine
from phosphor.engine import object_replace, lane_access, clipboard, transforms
from phosphor.engine.function_plot import FunctionPlot, PARAMETRIC_OBJECT, Variable
from phosphor.engine.composition import Clip, Project, clip_settings
from phosphor.storage.app_files import scene_document, scene_from_document, SCENE_VERSION
from phosphor.storage.project_files import project_document, project_from_document


SOURCE = 'k = var(1, 0, 2)\ndef x(s, t, p):\n    return k*s\ndef y(s, t, p):\n    return 0\n'
BAD = "def x(s, t, p):\n    return {'a': 1.0}['b']\ndef y(s, t, p):\n    return 0\n"
POINTS = ((0., 1., 'linear'), (4., 0., 'linear'))


def obj(source=SOURCE):
    return engine.Shape(solid=script.SCRIPT_OBJECT,
                        script=script.ScriptCode(source, detail=17, variables=script.synced_variables(source, ())))


def settings(*shapes):
    return engine.Settings(shapes=shapes, drive='frequency', frequency=transforms.Param(1.),
                           travel_mode='Faster travel', travel_speed=math.inf)


def plan(shape):
    return engine.inspect_plan(0, 60., (shape,), 'Faster travel', math.inf, 0., 1, 'Off', 120., None)


class ScriptEngineTests(unittest.TestCase):
    def test_rename_avoids_all_identifiers(self):
        for text in (SOURCE.replace('return k*s', 'k_2 = s\n    return k*k_2'),
                     SOURCE + 'def helper(k_2):\n    return k_2\n',
                     SOURCE + 'def k_2(a):\n    return a\n'):
            original = obj(text).script
            renamed = object_replace.renamed_clashes(original, {'k'})
            self.assertEqual(renamed.variables[0].name, 'k_3')
            script.validate_script(renamed)
        with patch.object(script, 'reserved_names', return_value=script.reserved_names() | {'k_2'}):
            self.assertEqual(object_replace.renamed_clashes(obj().script, {'k'}).variables[0].name, 'k_3')

    def test_one_part_per_script(self):
        # A Script is one polyline of Detail points, never also drawn through the generic geometry path.
        for shape in (obj(), replace(obj(), transforms=(transforms.new_transform('Spin'),))):
            result = plan(shape)
            provenance = result[-1]
            self.assertEqual(tuple(provenance.part_shape), (0,))
            route = engine.parametric_graph(16)[1]  # Detail 17: the same route a 17-step curve has.
            self.assertEqual(int(np.count_nonzero(provenance.part_of == 0)), len(route) + 1)

    def test_render_blocks_and_mute(self):
        scene = settings(obj(script.DEFAULT_SOURCE))
        times = np.arange(48000)/48000
        full = engine.render(times, scene)[0]
        small = np.concatenate([engine.render(times[i:i+480], scene)[0] for i in range(0, len(times), 480)])
        self.assertTrue(np.isfinite(full).all())
        self.assertEqual(full.tobytes(), small.tobytes())
        muted = settings(replace(obj(), muted=True))
        np.testing.assert_array_equal(engine.render(times[:480], muted)[0], engine.render(times[:480], settings())[0])

    def test_runtime_error_drops_object(self):
        broken = obj(BAD)
        times = np.arange(480)/48000
        np.testing.assert_array_equal(engine.render(times, settings(broken))[0], engine.render(times, settings())[0])
        plain = engine.Shape()
        np.testing.assert_array_equal(engine.render(times, settings(broken, plain))[0], engine.render(times, settings(plain))[0])
        self.assertIsNotNone(script.report(broken.script).error)
        vertices, _, _ = engine.shape_geometry(broken)
        np.testing.assert_array_equal(vertices, np.zeros((17, 3)))
        result = plan(broken)
        self.assertIn((0, 'error'), result[-1].absent)

    def test_path_window(self):
        shape = replace(obj(), path_start=transforms.Param(.75), path_trace=transforms.Param(.5))
        expected_s = .75 + .5*np.arange(17)/16
        expected_s = np.where(expected_s > 1, expected_s-1, expected_s)
        with patch('phosphor.engine.signal_engine.evaluate', wraps=script.evaluate) as evaluate:
            engine.render(np.array([0.]), settings(shape))
        np.testing.assert_array_equal(evaluate.call_args.args[1], expected_s)
        np.testing.assert_array_equal(script.evaluate(shape.script, expected_s, 0., 120.),
                                      np.column_stack((expected_s, np.zeros((17, 2)))))

    def test_inspection_does_not_cache(self):
        before = engine.scene_plan.cache_info()
        plan(obj())
        self.assertEqual(engine.scene_plan.cache_info(), before)

    def test_validate_without_running(self):
        with patch('phosphor.engine.script_object.evaluate', side_effect=AssertionError('ran script')):
            engine.validate(settings(obj()))
            engine.validate(settings(obj(BAD)))
        with self.assertRaisesRegex(ValueError, 'Script is missing'):
            engine.validate(settings(replace(obj(), script=None)))
        for active in (obj(), object_replace.replaced(obj(), PARAMETRIC_OBJECT)):
            for name in ('state', 'frame', 'var', 'range', 'len', 'cumsum'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    engine.validate(settings(replace(active, transform_variables=(Variable(name, 1., 0., 2.),))))

    def test_scene_project_clipboard_roundtrips(self):
        for shape in (obj(), object_replace.replaced(obj(), PARAMETRIC_OBJECT)):
            scene = settings(shape)
            document = scene_document(scene, 'drawing', '')
            self.assertEqual(document['version'], SCENE_VERSION)
            restored = scene_from_document(json.loads(json.dumps(document)))[0]
            self.assertEqual(restored.shapes[0], shape)
            self.assertEqual(object_replace.replaced(restored.shapes[0], script.SCRIPT_OBJECT).script, obj().script)
            project = Project(clips=(Clip(0., 4., scene),))
            self.assertEqual(project_from_document(json.loads(json.dumps(project_document(project)))), project)
            payload = clipboard.from_text(clipboard.to_text(clipboard.copy_clips(project, (0,))))
            pasted, selected = clipboard.paste_clips(project, payload, 4.)
            self.assertEqual(pasted.clips[selected[0]].settings, scene)

    def test_reader_version_and_checker(self):
        for shape in (obj(), object_replace.replaced(obj(), PARAMETRIC_OBJECT)):
            document = scene_document(settings(shape), 'drawing', '')
            document['version'] = SCENE_VERSION-1
            with self.assertRaisesRegex(ValueError, 'scene version 38'):
                scene_from_document(document)
        for source in ('import os', ' ' * (100 * 1024 * 1024)):
            with self.assertRaises(ValueError) as checked: script.check_script(source)
            document = scene_document(settings(obj()), 'drawing', '')
            document['shapes'][0]['script']['source'] = source
            with self.assertRaises(ValueError) as opened: scene_from_document(document)
            self.assertEqual(str(opened.exception), str(checked.exception))

    def test_replace_parking_hidden_and_rename(self):
        original = engine.Shape(solid=PARAMETRIC_OBJECT, plot=FunctionPlot(), hidden_lines=True, hidden_change='Fade')
        changed = object_replace.replaced(original, script.SCRIPT_OBJECT)
        back = object_replace.replaced(changed, PARAMETRIC_OBJECT)
        self.assertEqual(back.plot, original.plot)
        self.assertEqual(back.script, changed.script)
        for shape in (changed, back):
            self.assertTrue(shape.hidden_lines)
            self.assertEqual(shape.hidden_change, 'Fade')
        renamed = object_replace.renamed_clashes(obj().script, {'k'})
        self.assertIn('k_2 = var', renamed.source)
        self.assertIn('return k_2*s', renamed.source)
        self.assertEqual(renamed.variables[0].value, 1.)
        script.validate_script(renamed)
        text = SOURCE + '# k stays in a comment\n'
        self.assertIn('# k stays in a comment', script.renamed_source(text, 'k', 'k_2'))

    def test_lanes_bake_and_park(self):
        clip = Clip(2., 4., settings(obj()))
        key = ('variable', 0, 'k')
        self.assertIn(key, lane_access.automatable(clip))
        changed = lane_access.set_points(clip, key, POINTS)
        self.assertEqual(lane_access.get_points(changed, key), POINTS)
        baked = clip_settings(changed, engine.Settings(), 120.).shapes[0].script
        self.assertEqual(script.variable_values(baked, 0., 120.)['k'], 1.)
        self.assertEqual(script.variable_values(baked, 1., 120.)['k'], .5)
        parked = object_replace.replaced(changed.settings.shapes[0], PARAMETRIC_OBJECT)
        self.assertEqual(object_replace.kept_parked_lanes(parked), parked)
        parked_clip = replace(clip, settings=settings(parked))
        self.assertEqual(lane_access.get_points(parked_clip, ('parked', 0, 'k')), POINTS)
        self.assertEqual(lane_access.static_value(parked_clip, ('parked', 0, 'k')), 1.)
        self.assertIn('Script', lane_access.label(parked_clip, ('parked', 0, 'k')))
        restored = object_replace.replaced(parked, script.SCRIPT_OBJECT)
        self.assertEqual(restored.script.variables[0].points, POINTS)
        self.assertEqual(lane_access.get_points(clip, key), ())

    def test_topology_and_scene_stack(self):
        shape = replace(obj(), transforms=(transforms.new_transform('Fourier'),))
        times = np.arange(480)/48000
        fourier = engine.render(times, settings(shape))[0]
        self.assertTrue(np.isfinite(fourier).all())
        self.assertFalse(np.array_equal(fourier, engine.render(times, settings(obj()))[0]))
        scale = transforms.new_transform('Scale').with_param('x', transforms.Param(2.))
        scene = replace(settings(obj()), scene_stack=(scale,))
        base = engine.render(times, settings(obj()))[0]
        stacked = engine.render(times, scene)[0]
        np.testing.assert_array_equal(stacked[:, 0], 2*base[:, 0])
        plain = replace(obj(), transforms=(scale,), path_trace=transforms.Param(.5))
        window = replace(plain, transforms=())
        expected = engine.render(times, settings(window))[0]
        np.testing.assert_array_equal(engine.render(times, settings(plain))[0][:, 0], 2*expected[:, 0])


class ScriptPanelLogicTests(unittest.TestCase):
    """Execute the real panel methods with small widget doubles, without importing Qt."""
    def setUp(self):
        tree = ast.parse((Path(__file__).parents[2] / 'phosphor/editor/script_panel.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'ScriptPanel')
        names = {'structure', 'error_text', 'show_error', 'live_check', 'apply', 'propose',
                 'set_script', 'load_template', 'flush', 'update_report'}
        cls.bases = []; cls.body = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in names]
        namespace = dict(script_object=script, ScriptCode=script.ScriptCode, ScriptError=script.ScriptError,
                         check_script=script.check_script, validate_script=script.validate_script,
                         synced_variables=script.synced_variables, TEMPLATES=script.TEMPLATES,
                         renamed_clashes=object_replace.renamed_clashes, QSignalBlocker=lambda widget: None)
        exec(compile(ast.Module(body=[cls], type_ignores=[]), '<panel logic>', 'exec'), namespace)
        panel = self.panel = namespace['ScriptPanel']()
        class Editor:
            text = script.DEFAULT_SOURCE
            def toPlainText(self): return self.text
            def setPlainText(self, text): self.text = text
            def textCursor(self): return SimpleNamespace(position=lambda: 0, setPosition=lambda n: None)
            def setTextCursor(self, cursor): pass
            def set_error_line(self, line): self.line = line
        panel.editor = Editor(); panel.script = script.ScriptCode(); panel.applied = panel.script.source
        panel.reserved = set(); panel.variable_rows = []; panel.detail = Mock(); panel.templates = Mock()
        panel.error = Mock(); panel.error.text.return_value = ''; panel.status = Mock()
        panel._live_timer = Mock(); panel.build_variables = Mock(); panel.changed = Mock()
        panel.isVisible = lambda: True

    def test_template_validates_and_renames(self):
        p = self.panel; p.reserved = {'a'}
        p.load_template(1)
        self.assertIn('a_2 = var', p.editor.toPlainText())
        self.assertEqual(p.editor.toPlainText(), p.script.source)
        self.assertIn('renamed a_2', p.error.setText.call_args.args[0])
        p._live_timer.stop.assert_called()
        before = p.editor.toPlainText()
        with patch.object(script, 'validate_script', side_effect=script.ScriptError('bad')):
            # The method namespace binds validate_script directly.
            with patch.dict(p.propose.__globals__, validate_script=script.validate_script):
                p.load_template(2)
        self.assertEqual(p.editor.toPlainText(), before)

    def test_live_check_reserved_variable(self):
        p = self.panel; p.editor.text = SOURCE; p.reserved = {'k'}
        p.live_check()
        self.assertIn('k is a variable of this object', p.error.setText.call_args.args[0])

    def test_owner_resets_identical_source_draft(self):
        p = self.panel
        p.set_script(p.script, owner=('Sandbox', None, 0, 'one'))
        p.editor.text += '\nimport os'; draft = p.editor.text
        p.set_script(p.script, owner=('Sandbox', None, 0, 'one'))
        self.assertEqual(p.editor.text, draft)
        p.error.reset_mock()
        p.set_script(p.script, owner=('Sandbox', None, 1, 'two'))
        self.assertEqual(p.editor.text, p.script.source)
        p.error.setText.assert_called_with('')

    def test_report_does_not_mark_draft(self):
        p = self.panel; p.editor.text += '\n# draft'
        with patch.object(script, 'report', return_value=script.Report('bad', 2, 0., False, 1)):
            p.update_report()
            self.assertIsNone(p.editor.line)
            p.editor.text = p.applied; p.update_report()
            self.assertEqual(p.editor.line, 2)

    def test_flush_pending_draft(self):
        p = self.panel; p.editor.text += '\n# valid draft'
        self.assertTrue(p.flush())
        self.assertEqual(p.script.source, p.editor.text)
        p.changed.emit.assert_called_once()
        applied = p.script.source; p.editor.text += '\nimport os'
        self.assertFalse(p.flush())
        self.assertEqual(p.script.source, applied)
        self.assertIn('Import', p.error.setText.call_args.args[0])
        p.editor.text = applied + '\n# hidden'; p.isVisible = lambda: False
        self.assertFalse(p.flush()); self.assertEqual(p.script.source, applied)

    def test_save_and_close_flush_first(self):
        tree = ast.parse((Path(__file__).parents[2] / 'phosphor/editor/qt_app.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Window')
        class Flushed(Exception): pass
        # confirm_save and confirm_project also run when opening a recent file, an example or a new project.
        for name in ('save_scene', 'save_project', 'confirm_all', 'confirm_save', 'confirm_project'):
            method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
            namespace = {}; exec(compile(ast.Module(body=[method], type_ignores=[]), '<window logic>', 'exec'), namespace)
            window = SimpleNamespace(script_panel=SimpleNamespace(flush=Mock(side_effect=Flushed)))
            with self.subTest(name=name), self.assertRaises(Flushed):
                namespace[name](window, 'closing') if name.startswith('confirm') else namespace[name](window)


if __name__ == '__main__': unittest.main()
