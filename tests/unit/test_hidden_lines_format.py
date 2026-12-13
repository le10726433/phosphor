"""HL1a: bounded surfaces, format gates and portable frozen payloads."""
import base64
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

import numpy as np

from phosphor.engine import clipboard, video_trace
from phosphor.engine.composition import Clip, Project, empty_settings
from phosphor.engine.model_animation import ModelAnimation
from phosphor.engine.model_object import Model, MODEL_OBJECT, OCCLUDER_BOUND, OCCLUDER_MAX_VERTICES
from phosphor.engine.signal_engine import Shape, Settings, validate
from phosphor.editor.history import heavy_payloads
from phosphor.storage import autosave
from phosphor.storage.app_files import scene_document, scene_from_document, SCENE_VERSION, HIDDEN_LINES_VERSION, MODEL_CLIPS_VERSION
from phosphor.storage.project_files import project_document, project_from_document
from tests.unit.scene_versions import downgrade


POINTS = np.array([[-1.5, -1.5, 0.], [1.5, -1.5, 0.], [0., 1.5, 0.], [0., 0., 1.5]])
FACES = np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]])


def model(animated=False):
    vertices = ((0., 0., 0.), (.5, 0., 0.), (0., .5, 0.))
    m = Model('Surface', vertices, ((0, 1), (1, 2)),
              occluder_vertices=Model.encode_occluder(POINTS, FACES)[0],
              occluder_triangles=Model.encode_occluder(POINTS, FACES)[1])
    if animated:
        clip = ModelAnimation.from_frames([vertices, vertices], 1., 1., [POINTS, POINTS*.9])
        clips = (replace(clip, name='A'), replace(clip, name='B'))
        m = replace(m, animation=clips[0], clips=clips)
    return m


def document(m=None, **kwargs):
    shape = Shape(**kwargs) if m is None else Shape(solid=MODEL_OBJECT, model=m, **kwargs)
    return scene_document(Settings(shapes=(shape,)), 'drawing', '')


class HiddenLinesFormatTests(unittest.TestCase):
    def test_flag(self):
        self.assertGreaterEqual(SCENE_VERSION, HIDDEN_LINES_VERSION)
        self.assertNotIn('hidden_lines', document()['shapes'][0])
        doc = document(hidden_lines=True)
        self.assertTrue(scene_from_document(doc)[0].shapes[0].hidden_lines)
        old = deepcopy(doc); old['version'] = HIDDEN_LINES_VERSION-1
        with self.assertRaisesRegex(ValueError, f'Hidden lines require scene version {HIDDEN_LINES_VERSION}'):
            scene_from_document(old)
        for bad in (1, 'yes', None):
            doc['shapes'][0]['hidden_lines'] = bad
            with self.assertRaisesRegex(ValueError, 'Hidden lines must be a boolean flag'):
                scene_from_document(doc)
            with self.assertRaisesRegex(ValueError, 'Hidden lines must be a boolean flag'):
                validate(Settings(shapes=(Shape(hidden_lines=bad),)))

    def test_model_roundtrip_and_bad_data(self):
        m = model()
        loaded = Model.read(json.loads(json.dumps(m.document())))
        self.assertEqual(loaded, m)
        np.testing.assert_array_equal(loaded.occluder_points, POINTS.astype('<f4').astype(float))
        np.testing.assert_array_equal(loaded.occluder_faces, FACES)
        for array in (loaded.occluder_points, loaded.occluder_faces):
            self.assertFalse(array.flags.writeable)
            with self.assertRaises(ValueError): array.setflags(write=True)
        for key in ('occluder_vertices', 'occluder_triangles'):
            doc = m.document(); doc.pop(key)
            with self.assertRaises(ValueError): Model.read(doc)
            for bad in ('!', 1, 'A'*600000):
                doc = m.document(); doc[key] = bad
                with self.assertRaises(ValueError): Model.read(doc)
        for points, faces in ((POINTS, [[0, 1, 4]]), (POINTS, [[0, 0, 2]]),
                              (POINTS*(OCCLUDER_BOUND+1), FACES), (POINTS*np.nan, FACES),
                              (POINTS[:2], [[0, 1, 0]])):
            v, f = Model.encode_occluder(points, faces)
            with self.assertRaises(ValueError):
                Model.read(replace(m, occluder_vertices=v, occluder_triangles=f).document())
        for raw in (b'x', b'\0'*(OCCLUDER_MAX_VERTICES*12+12)):
            doc = m.document(); doc['occluder_vertices'] = base64.b64encode(zlib.compress(raw)).decode('ascii')
            with self.assertRaises(ValueError): Model.read(doc)
        self.assertEqual(Model().occluder_points.shape, (0, 3))
        self.assertEqual(Model().occluder_faces.shape, (0, 3))

    def test_hash_equality_and_pickle(self):
        m = model(); other = Model.read(m.document())
        self.assertEqual(m, other)
        self.assertIs(m.__dict__['_same'], other.__dict__['_same'])
        self.assertEqual(m, other)
        plain = replace(m, occluder_vertices=b'', occluder_triangles=b'')
        self.assertNotEqual(m, plain)
        self.assertNotEqual(hash(m), hash(plain))
        self.assertEqual(hash(plain), hash((plain.name, plain.vertices, plain.edges)))
        animated = model(True)
        old = replace(animated, occluder_vertices=b'', occluder_triangles=b'',
                      animation=None, clips=tuple(replace(c, occluder=None) for c in animated.clips))
        self.assertEqual(hash(old), hash((old.name, old.vertices, old.edges, old.clips, old.active_index())))
        clip = old.clips[0]
        self.assertEqual(hash(clip), hash((clip.fps, clip.duration, clip.count, clip.vertex_count, clip.box, clip.data, clip.name)))
        legacy = replace(old, clips=(), animation=clip)
        self.assertEqual(hash(legacy), hash((legacy.name, legacy.vertices, legacy.edges, clip)))
        for value in (m, animated):
            self.assertEqual(pickle.loads(pickle.dumps(value)), value)

    def test_clips_and_nested_validation(self):
        m = model(True); m.validate()
        self.assertEqual(Model.read(m.document()), m)
        for clips in ((m.clips[0], replace(m.clips[1], occluder=None)),
                      tuple(replace(c, occluder=None) for c in m.clips)):
            with self.assertRaisesRegex(ValueError, 'Model surfaces do not match the model'):
                replace(m, animation=None, clips=clips).validate()
        with self.assertRaisesRegex(ValueError, 'Model surfaces do not match the model'):
            replace(m, occluder_vertices=b'', occluder_triangles=b'').validate()
        clip = m.clips[0]
        for nested in (replace(clip.occluder, fps=2.), replace(clip.occluder, occluder=clip.occluder)):
            with self.assertRaises(ValueError): replace(clip, occluder=nested).validate()
        bad = clip.document(); bad['occluder']['occluder'] = clip.occluder.document()
        with self.assertRaises(ValueError): ModelAnimation.read(bad)
        # Each component fits alone, but their combined decoded size exceeds the budget.
        with patch('phosphor.engine.model_animation.MAX_FRAME_BYTES', 60):
            clip.occluder.validate(OCCLUDER_BOUND)
            replace(clip, occluder=None).validate()
            with self.assertRaisesRegex(ValueError, '16 MB'):
                clip.validate()

    def test_gates(self):
        for parked in (False, True):
            for animated in (False, True):
                m = model(animated)
                shape = Shape(model=m) if parked else Shape(solid=MODEL_OBJECT, model=m)
                doc = scene_document(Settings(shapes=(shape,)), 'drawing', '')
                old = downgrade(doc, HIDDEN_LINES_VERSION-1)
                target = old['shapes'][0]['parked' if parked else 'model']
                if parked: target['model'] = m.document()
                else: old['shapes'][0]['model'] = m.document()
                with self.assertRaisesRegex(ValueError, f'Model surfaces require scene version {HIDDEN_LINES_VERSION}'):
                    scene_from_document(old)
                if animated:
                    old = downgrade(doc, MODEL_CLIPS_VERSION-1)
                    target = old['shapes'][0].get('parked', old['shapes'][0])
                    target['model'] = m.document()
                    with self.assertRaisesRegex(ValueError, f'Model animation choices require scene version {MODEL_CLIPS_VERSION}'):
                        scene_from_document(old)
        m = model(True)
        doc = downgrade(document(m), 17)
        doc['shapes'][0]['model'] = replace(m, animation=replace(m.clips[0], name=''), clips=()).document()
        with self.assertRaisesRegex(ValueError, 'Model animation requires scene version 18'):
            scene_from_document(doc)

    def test_bake_and_budget(self):
        m = model(True)
        with TemporaryDirectory() as folder:
            path = Path(folder)/'test.phtrace'
            path.write_text(json.dumps(dict(format=video_trace.BAKE_FORMAT, version=video_trace.BAKE_VERSION,
                                           key='test', model=m.document())), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Trace bakes cannot carry model surfaces'):
                video_trace.read_bake(path, 'test')
        def weight(value, trace=False):
            shape = Shape(trace=SimpleNamespace(model=value, settings=SimpleNamespace(brush=None))) if trace else Shape(model=value)
            return sum(heavy_payloads(SimpleNamespace(settings=Settings(shapes=(shape,)))).values())
        plain = replace(m, occluder_vertices=b'', occluder_triangles=b'', animation=None,
                        clips=tuple(replace(c, occluder=None) for c in m.clips))
        for trace in (False, True): self.assertGreater(weight(m, trace), weight(plain, trace))

    def test_all_roundtrips_and_downgrade(self):
        shape = Shape(solid=MODEL_OBJECT, model=model(True), hidden_lines=True)
        settings = replace(empty_settings(), shapes=(shape,))
        def check(settings):
            self.assertTrue(settings.shapes[0].hidden_lines)
            self.assertEqual(settings.shapes[0].model, shape.model)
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
        with self.assertRaisesRegex(ValueError, 'Hidden lines cannot be represented before scene version'):
            downgrade(doc, HIDDEN_LINES_VERSION-1)
        for parked in (False, True):
            doc = document() if parked else document(shape.model)
            if parked: doc['shapes'][0]['parked'] = {'model': shape.model.document()}
            old = downgrade(doc, HIDDEN_LINES_VERSION-1)
            target = old['shapes'][0].get('parked', old['shapes'][0])['model']
            self.assertNotIn('occluder_vertices', target)
            self.assertNotIn('occluder_triangles', target)
            self.assertTrue(all('occluder' not in c for c in target['animations']))
            scene_from_document(old)


if __name__ == '__main__':
    unittest.main()
