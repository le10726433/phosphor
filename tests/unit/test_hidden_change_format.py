"""HL1c: hidden-line change format gates and frozen object round trips."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from phosphor.engine import clipboard
from phosphor.engine.composition import Clip, Project, empty_settings
from phosphor.engine.object_replace import replaced
from phosphor.engine.signal_engine import Shape, Settings, validate, HIDDEN_CHANGES
from phosphor.editor.history import describe_scene
from phosphor.storage import autosave
from phosphor.storage.app_files import scene_document, scene_from_document, SCENE_VERSION, HIDDEN_CHANGE_VERSION, HIDDEN_LINES_VERSION
from phosphor.storage.project_files import project_document, project_from_document
from tests.unit.scene_versions import downgrade


class HiddenChangeFormatTests(unittest.TestCase):
    def test_default_and_roundtrip(self):
        self.assertGreaterEqual(SCENE_VERSION, HIDDEN_CHANGE_VERSION)
        self.assertEqual(HIDDEN_CHANGES, ('Instant', 'Fade'))
        self.assertEqual(Shape().hidden_change, 'Instant')
        for solid, hide in (('Cube', False), ('Cube', True), ('Square (2D)', False)):
            for change in HIDDEN_CHANGES:
                with self.subTest(solid=solid, hide=hide, change=change):
                    shape = Shape(solid=solid, hidden_lines=hide, hidden_change=change)
                    settings = Settings(shapes=(shape,))
                    validate(settings)
                    doc = scene_document(settings, 'drawing', '')
                    if change == 'Instant': self.assertNotIn('hidden_change', doc['shapes'][0])
                    else: self.assertEqual(doc['shapes'][0]['hidden_change'], change)
                    restored = scene_from_document(json.loads(json.dumps(doc)))[0].shapes[0]
                    self.assertEqual(restored, shape)
                    doc['shapes'][0]['hidden_change'] = change
                    self.assertEqual(scene_from_document(doc)[0].shapes[0], shape)
                    self.assertEqual(pickle.loads(pickle.dumps(shape)), shape)
                    self.assertEqual(hash(shape), hash(shape._fields()))
        self.assertNotEqual(Shape(), Shape(hidden_change='Fade'))

    def test_gate_with_and_without_hide(self):
        for hide in (False, True):
            for change in HIDDEN_CHANGES:
                doc = scene_document(Settings(shapes=(Shape(hidden_lines=hide),)), 'drawing', '')
                doc['version'] = HIDDEN_CHANGE_VERSION-1
                self.assertEqual(scene_from_document(doc)[0].shapes[0].hidden_change, 'Instant')
                doc['shapes'][0]['hidden_change'] = change
                with self.subTest(hide=hide, change=change):
                    with self.assertRaisesRegex(ValueError, f'Hidden-line change requires scene version {HIDDEN_CHANGE_VERSION}\\.'):
                        scene_from_document(doc)
        doc['shapes'][0]['hidden_change'] = None
        with self.assertRaisesRegex(ValueError, f'Hidden-line change requires scene version {HIDDEN_CHANGE_VERSION}\\.'):
            scene_from_document(doc)

    def test_validate_refuses_other_values(self):
        for bad in ('fade', 1, None, ''):
            with self.subTest(value=bad):
                with self.assertRaisesRegex(ValueError, 'Hidden-line change must be Instant or Fade\\.'):
                    validate(Settings(shapes=(Shape(hidden_change=bad),)))
                doc = scene_document(Settings(shapes=(Shape(),)), 'drawing', '')
                doc['shapes'][0]['hidden_change'] = bad
                with self.assertRaisesRegex(ValueError, 'Hidden-line change must be Instant or Fade\\.'):
                    scene_from_document(doc)

    def test_all_roundtrips(self):
        for solid, hide in (('Cube', True), ('Cube', False), ('Square (2D)', False)):
            shape = Shape(solid=solid, hidden_lines=hide, hidden_change='Fade')
            settings = replace(empty_settings(), shapes=(shape,))
            def check(settings):
                self.assertEqual(settings.shapes[0], shape)
            with self.subTest(solid=solid, hide=hide):
                doc = scene_document(settings, 'drawing', '')
                check(scene_from_document(json.loads(json.dumps(doc)))[0])
                project = Project(clips=(Clip(0., 4., settings, name='Surface'),))
                check(project_from_document(json.loads(json.dumps(project_document(project)))).clips[0].settings)
                payload = clipboard.from_text(clipboard.to_text(clipboard.copy_clips(project, (0,))))
                pasted, _ = clipboard.paste_clips(project, payload, 8.)
                check(pasted.clips[-1].settings)
                with TemporaryDirectory() as folder:
                    path = Path(folder)/'recovery.json'
                    autosave.document_writer('Sandbox', (settings, 'drawing', ''))(path)
                    check(scene_from_document(json.loads(path.read_text(encoding='utf-8')))[0])

    def test_downgrade(self):
        doc = scene_document(Settings(shapes=(Shape(hidden_lines=True, hidden_change='Fade'),)), 'drawing', '')
        original = deepcopy(doc)
        for version in (HIDDEN_CHANGE_VERSION-1, HIDDEN_LINES_VERSION-1):
            with self.assertRaisesRegex(ValueError, f'Fade cannot be represented before scene version {HIDDEN_CHANGE_VERSION}\\.'):
                downgrade(doc, version)
            self.assertEqual(doc, original)
        doc['shapes'][0]['hidden_change'] = 'Instant'
        expected = deepcopy(doc)
        expected['version'] = HIDDEN_CHANGE_VERSION-1
        expected['shapes'][0].pop('hidden_change')
        old = downgrade(doc, HIDDEN_CHANGE_VERSION-1)
        self.assertEqual(old, expected)
        self.assertEqual(scene_from_document(old)[0].shapes[0].hidden_change, 'Instant')

    def test_replace_keeps_it(self):
        shape = Shape(solid='Cube', hidden_lines=True, hidden_change='Fade')
        self.assertEqual(replaced(shape, 'Tetrahedron'), replace(shape, solid='Tetrahedron'))

    def test_undo_label(self):
        before = Settings(shapes=(Shape(),))
        after = replace(before, shapes=(replace(before.shapes[0], hidden_change='Fade'),))
        self.assertEqual(describe_scene(SimpleNamespace(settings=before, mode='drawing'),
                                        SimpleNamespace(settings=after, mode='drawing')), 'Hidden-line change')


if __name__ == '__main__': unittest.main()
