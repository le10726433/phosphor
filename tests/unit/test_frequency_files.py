"""Scene frequency version gates and context-sensitive legacy migration."""
from copy import deepcopy
import json
import tempfile
from pathlib import Path
from dataclasses import replace
from unittest import TestCase
import numpy as np

from phosphor.storage import app_files as af, project_files as pf
from phosphor.engine import clipboard, composition as c
from phosphor.engine.signal_engine import Settings, validate
from phosphor.engine.transforms import Param
from phosphor.audio.score_source import SCALE_NAME, TONE_SOURCE


def legacy(value=.5):
    doc = af.scene_document(Settings(), 'drawing', '')
    doc['version'] = af.FREQUENCY_VERSION - 1
    doc['settings'].pop('drive'); doc['settings'].pop('frequency')
    doc['settings'].pop('frequency_anchor')
    doc['settings'].update(source=TONE_SOURCE, tone_frequency=value)
    return doc


class FrequencyFileTests(TestCase):
    def test_roundtrip(self):
        settings = Settings(drive='frequency', frequency=Param(440., '110+p', ((0., .25, 'linear'), (8., 1., 'hold'))))
        doc = af.scene_document(settings, 'drawing', '')
        self.assertEqual(doc['version'], af.SCENE_VERSION)
        self.assertEqual(set(doc['settings']), set(af.GLOBAL_FIELDS))
        self.assertEqual(af.scene_from_document(doc)[0], settings)
        project = c.Project(clips=(c.Clip(0., 8., settings),))
        saved = pf.project_document(project)
        self.assertEqual(saved['version'], pf.PROJECT_VERSION)
        self.assertEqual(pf.project_from_document(saved), project)
        self.assertEqual(af.scene_document(Settings(), 'drawing', '')['settings']['frequency'], 110.)

    def test_legacy_contexts(self):
        doc = legacy()
        original = deepcopy(doc)
        sandbox = af.scene_from_document(doc)[0]
        self.assertEqual((sandbox.drive, sandbox.frequency, sandbox.source), ('frequency', Param(.5), SCALE_NAME))
        clip = af.scene_from_document(doc, clip=True)[0]
        self.assertEqual((clip.drive, clip.frequency, clip.source), ('notes', Param(.5), SCALE_NAME))
        self.assertEqual(clipboard._scene(doc)[0], clip)
        project = c.Project(notes=(c.Note(0., 4., 69),), clips=(c.Clip(0., 8., Settings()),))
        saved = pf.project_document(project)
        saved['version'] = 12
        saved['clips'][0]['scene'] = doc
        loaded = pf.project_from_document(saved)
        self.assertEqual(loaded.clips[0].settings, clip)
        ts = np.arange(4800)/48000.
        expected = replace(loaded, clips=tuple(replace(c, settings=replace(c.settings, drive='notes')) for c in loaded.clips))
        self.assertTrue(np.array_equal(c.render_song(ts, loaded, Settings()), c.render_song(ts, expected, Settings())))
        payload = clipboard.copy_clips(project, (0,))
        payload['clips'][0]['scene'] = doc
        pasted = clipboard.paste_clips(c.Project(), payload, 0.)
        self.assertEqual(pasted[0].clips[0].settings, clip)
        self.assertEqual(doc, original)
        doc['settings']['source'] = SCALE_NAME
        self.assertEqual(af.scene_from_document(doc)[0].drive, 'notes')

    def test_refusals(self):
        doc = af.scene_document(Settings(), 'drawing', '')
        for key, value, message in (('drive', 'invalid', 'Unknown scene drive'),
                                    ('frequency', 0., 'Frequency'), ('frequency', 20001., 'Frequency'),
                                    ('source', TONE_SOURCE, 'Single tone was replaced'),
                                    ('tone_frequency', 110., 'settings')):
            changed = deepcopy(doc); changed['settings'][key] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, message):
                af.scene_from_document(changed)
        for key in ('drive', 'frequency', 'frequency_anchor'):
            changed = legacy(); changed['settings'][key] = doc['settings'][key]
            with self.assertRaisesRegex(ValueError, 'Frequency drive requires scene version'):
                af.scene_from_document(changed)
        for value in (0., 20001.):
            with self.assertRaises(ValueError): af.scene_from_document(legacy(value))
        with self.assertRaisesRegex(ValueError, 'Invalid clipboard scene'):
            clipboard._scene(dict(doc, settings={}))

    def test_anchor_validation(self):
        bad = [[], [0, 0], [0, 0, 110, 2], [-1, 0, 110], [2.5, 0, 110],
               [True, 0, 110], [0, 1., 110], [0, -.1, 110], [0, 0, 0], [0, 0, 20001]]
        for index in range(3):
            for value in (float('nan'), float('inf'), -float('inf')):
                anchor = [0, .25, 110.]; anchor[index] = value; bad.append(anchor)
        for anchor in bad:
            with self.subTest(anchor=anchor):
                with self.assertRaisesRegex(ValueError, 'Frequency anchor:'):
                    validate(Settings(frequency_anchor=tuple(anchor)))
                doc = af.scene_document(Settings(), 'drawing', '')
                doc['settings']['frequency_anchor'] = anchor
                with self.assertRaisesRegex(ValueError, 'Frequency anchor:'):
                    af.scene_from_document(doc)
        with self.assertRaisesRegex(ValueError, 'Frequency anchor:'):
            validate(Settings(frequency_anchor=[0, .25, 110.]))
        doc = af.scene_document(Settings(), 'drawing', '')
        del doc['settings']['frequency_anchor']
        with self.assertRaisesRegex(ValueError, 'settings'): af.scene_from_document(doc)

    def test_anchor_roundtrips_and_history(self):
        from phosphor.editor.render_cache import same_signal_project
        from phosphor.editor.history import LIVE_FIELDS
        from tests.unit.scene_versions import downgrade, downgrade_settings
        settings = Settings(frequency_anchor=(123, .25, 110.))
        doc = af.scene_document(settings, 'drawing', '')
        self.assertEqual(doc['settings']['frequency_anchor'], [123, .25, 110.])
        self.assertEqual(af.scene_from_document(json.loads(json.dumps(doc)))[0], settings)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scene.json'
            path.write_text(json.dumps(doc), encoding='utf-8')
            self.assertEqual(af.read_scene(path)[0], settings)
        project = c.Project(clips=(c.Clip(0., 8., settings),))
        saved = pf.project_document(project)
        self.assertEqual(pf.project_from_document(saved), project)
        self.assertEqual(pf.project_from_document(json.loads(json.dumps(saved))), project)
        pasted, *_ = clipboard.paste_clips(c.Project(), clipboard.copy_clips(project, (0,)), 0.)
        self.assertEqual(pasted.clips[0].settings.frequency_anchor, settings.frequency_anchor)
        other = replace(project, clips=(replace(project.clips[0], settings=Settings()),))
        self.assertFalse(same_signal_project(project, other))
        self.assertNotIn('frequency_anchor', LIVE_FIELDS)
        empty = af.scene_document(Settings(), 'drawing', '')
        self.assertNotIn('frequency_anchor', downgrade(empty, 34)['settings'])
        with self.assertRaises(ValueError): downgrade(doc, 34)
        with self.assertRaises(ValueError): downgrade_settings(doc['settings'])
