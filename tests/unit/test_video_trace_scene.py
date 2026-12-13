"""Video trace objects in scenes and projects (scene version 27)."""
from tests.unit.scene_versions import downgrade
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from phosphor.editor.history import SceneState, heavy_payloads
from phosphor.engine.composition import Clip, Project
from phosphor.engine.model_animation import ModelAnimation, Playback
from phosphor.engine.model_object import MODEL_OBJECT
from phosphor.engine.object_replace import replaced
from phosphor.engine import signal_engine
from phosphor.engine.signal_engine import Shape, Settings, posed_object, render, scene_plan
from phosphor.engine.trace_geometry import TraceSettings, bake_frames, trace_route
from phosphor.engine.transforms import SCALE, SUBDIVIDE, Param, new_transform
from phosphor.engine import video_trace
from phosphor.engine.video_trace import (
    BAKE_SUFFIX, VIDEO_TRACE_OBJECT, clear_cache, make_trace, traces_folder, write_bake,
)
from phosphor.storage.app_files import SCENE_VERSION, VIDEO_TRACE_VERSION, scene_document, scene_from_document
from phosphor.storage.project_files import read_project, save_project, save_project_bakes
from tests.fixtures.video_frames import moving_shapes

POINTS = 64
TRACE_SETTINGS = TraceSettings(points=POINTS, max_strokes=2)
def moving_trace(count=31):
    model = bake_frames(moving_shapes(count, 96, 64), 30., TRACE_SETTINGS)
    return make_trace('', 'moving shapes.mp4', 0, '', 0., (count - 1) / 30., 30.,
                      TRACE_SETTINGS, model)


def trace_shape(trace, animation=Playback(mode='Ping-pong')):
    return Shape(solid=VIDEO_TRACE_OBJECT, trace=trace, animation=animation)


def model_shape(trace, animation=Playback(mode='Ping-pong')):
    return Shape(solid=MODEL_OBJECT, model=trace.model, animation=animation)


class VideoTraceSceneTest(unittest.TestCase):
    def setUp(self):
        clear_cache()

    def tearDown(self):
        clear_cache()

    def test_round_trip(self):
        trace = moving_trace()
        settings = Settings(shapes=(trace_shape(trace),))
        document = scene_document(settings, 'drawing', '')
        self.assertNotIn('animation', json.dumps(document['shapes'][0]['trace']))
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            folder, store = root / 'bakes', root / 'store'
            folder.mkdir()
            store.mkdir()
            write_bake(folder, trace.model)
            with mock.patch('phosphor.engine.video_trace.store_dir', return_value=store):
                restored, mode, device = scene_from_document(document, bake_folders=(folder,))
        self.assertEqual((mode, device), ('drawing', ''))
        self.assertEqual(restored, settings)
        self.assertFalse(restored.shapes[0].trace.missing_bake)

    def test_missing_bake(self):
        trace = moving_trace()
        document = scene_document(Settings(shapes=(trace_shape(trace),)), 'drawing', '')
        notices = []
        with tempfile.TemporaryDirectory() as root:
            store = Path(root) / 'store'
            store.mkdir()
            with mock.patch('phosphor.engine.video_trace.store_dir', return_value=store):
                restored, _, _ = scene_from_document(document, notices=notices)
        shape = restored.shapes[0]
        self.assertTrue(shape.trace.missing_bake)
        self.assertIsNone(shape.trace.model.animation)
        self.assertEqual(len(notices), 1)
        times = np.arange(480, dtype=float) / 48000.
        drawing, music, output = render(times, restored)
        self.assertEqual(drawing.shape, (len(times), 2))

    def test_version_guard(self):
        trace = moving_trace()
        document = scene_document(Settings(shapes=(trace_shape(trace),)), 'drawing', '')
        with self.assertRaisesRegex(ValueError, f'require scene version {VIDEO_TRACE_VERSION}'):
            scene_from_document(downgrade(document, VIDEO_TRACE_VERSION - 1))

    def test_playback_equals_model(self):
        trace = moving_trace()
        traced, modelled = trace_shape(trace), model_shape(trace)
        for seconds in (0., .13, .47, .75, 1.9):
            with self.subTest(seconds=seconds):
                np.testing.assert_array_equal(posed_object(seconds, traced)[0],
                                              posed_object(seconds, modelled)[0])

    def test_topology_animates(self):
        trace = moving_trace()
        subdivide = new_transform(SUBDIVIDE).with_param('pieces', Param(4.))
        scene_plan.cache_clear()
        for build in (trace_shape, model_shape):
            shape = replace(build(trace, animation=Playback(mode='Ping-pong')),
                            transforms=(subdivide,))
            first = scene_plan(0, 60., (shape,), 'No changes', 8.)
            later = scene_plan(30, 60., (shape,), 'No changes', 8.)
            with self.subTest(shape=shape.solid):
                self.assertFalse(np.allclose(first[0] + first[1], later[0] + later[1]))

    def test_frame_cost_bounded(self):
        trace = moving_trace()
        shape = trace_shape(trace)
        scene_plan.cache_clear()
        trace_route.cache_clear()
        original = ModelAnimation.at
        with mock.patch.object(ModelAnimation, 'at', autospec=True, wraps=original) as counting:
            scene_plan(0, 60., (shape,), 'No changes', 8.)
            misses = trace_route.cache_info().misses
            self.assertEqual(counting.call_count, 1)
            scene_plan(1, 60., (shape,), 'No changes', 8.)
            self.assertEqual(counting.call_count, 2)
            self.assertEqual(trace_route.cache_info().misses, misses)

    def test_position_steps_read_this_frame(self):
        """A step reading s (route position) gets this frame's vertices, not frame 0's."""
        trace = moving_trace()
        scale = new_transform(SCALE)
        scale = replace(scale, params=(Param(1., '1+0.1*s'),) + scale.params[1:])
        for build in (trace_shape, model_shape):
            shape = replace(build(trace), transforms=(scale,))
            seen = []
            original = signal_engine.cached_route_positions
            def spy(vertices, route):
                seen.append(np.array(vertices, dtype=float)); return original(vertices, route)
            scene_plan.cache_clear()
            with mock.patch.object(signal_engine, 'cached_route_positions', spy):
                scene_plan(30, 60., (shape,), 'No changes', 8.)
            with self.subTest(shape=shape.solid):
                np.testing.assert_array_equal(seen[-1], trace.model.animation.at(.5, shape.animation))

    def test_mismatched_bake_falls_back(self):
        """A bake whose frame rate differs from the recipe is not attached: the still is drawn."""
        trace = moving_trace()
        document = scene_document(Settings(shapes=(trace_shape(trace),)), 'drawing', '')
        document['shapes'][0]['trace']['fps'] = 24.
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            write_bake(folder, trace.model); clear_cache()
            with mock.patch('phosphor.engine.video_trace.store_dir', return_value=folder / 'store'):
                notices = []
                restored, _, _ = scene_from_document(document, bake_folders=(folder,), notices=notices)
        self.assertTrue(restored.shapes[0].trace.missing_bake)
        self.assertEqual(len(notices), 1)

    def test_replace_round_trip(self):
        trace = moving_trace()
        trimmed = trace_shape(trace, animation=Playback(trim_in=.2))
        parked = replaced(trimmed, 'Cube')
        self.assertEqual(parked.solid, 'Cube')
        self.assertIs(parked.trace, trace)
        document = scene_document(Settings(shapes=(parked,)), 'drawing', '')
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            folder, store = root / 'bakes', root / 'store'
            folder.mkdir()
            store.mkdir()
            write_bake(folder, trace.model)
            with mock.patch('phosphor.engine.video_trace.store_dir', return_value=store):
                restored, _, _ = scene_from_document(document, bake_folders=(folder,))
                back = replaced(restored.shapes[0], VIDEO_TRACE_OBJECT)
        self.assertEqual(restored.shapes[0].solid, 'Cube')
        self.assertEqual(back.solid, VIDEO_TRACE_OBJECT)
        self.assertEqual(back.trace, trace)
        self.assertFalse(back.trace.missing_bake)
        self.assertEqual(back.animation, Playback(trim_in=.2))
        # A model's trim never leaks into a trace, or back into a model.
        model = Shape(solid=MODEL_OBJECT, model=trace.model, animation=Playback(trim_in=.2))
        self.assertEqual(replaced(model, VIDEO_TRACE_OBJECT, trace=trace).animation, Playback())
        self.assertEqual(replaced(trimmed, MODEL_OBJECT, model=trace.model).animation, Playback())

    def test_project_bakes(self):
        trace = moving_trace()
        project = Project(clips=(Clip(0., 1., Settings(shapes=(trace_shape(trace),)), 'drawing'),))
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            path, store = root / 'song.project.json', root / 'store'
            store.mkdir()
            save_project(path, project)
            self.assertEqual(save_project_bakes(path, project), 1)
            self.assertTrue((traces_folder(path) / f'{trace.key}{BAKE_SUFFIX}').is_file())
            clear_cache()
            with mock.patch('phosphor.engine.video_trace.store_dir', return_value=store):
                restored = read_project(path)
        self.assertFalse(restored.clips[0].settings.shapes[0].trace.missing_bake)

    def test_heavy_payloads(self):
        trace = moving_trace()
        found = heavy_payloads(SceneState(Settings(shapes=(trace_shape(trace),))))
        self.assertIn(id(trace.model), found)
        self.assertGreater(found[id(trace.model)], 0)


if __name__ == '__main__':
    unittest.main()
