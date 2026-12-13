"""Brush format, scene gates and supplied-mask tracing."""
from tests.unit.scene_versions import downgrade
import copy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock
import zlib

import numpy as np

from phosphor.editor.history import heavy_payloads
from phosphor.engine.trace_mask import (
    BrushMask, MaskKey, MAX_KEYFRAMES, MAX_MASK_BYTES, MIN_SIDE, MAX_SIDE, resize_mask, index_of,
)
from phosphor.engine.trace_geometry import TraceSettings, bake_frames, frame_mask, frame_strokes
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT, clear_cache, make_trace, write_bake
from phosphor.storage.app_files import (
    SCENE_VERSION, VIDEO_TRACE_VERSION, BRUSH_MASK_VERSION, SMART_TRACK_VERSION, scene_document, scene_from_document,
)
from tests.fixtures.video_frames import moving_shapes, ring


class TraceMaskTest(unittest.TestCase):
    def setUp(self):
        self.mask = np.zeros((24, 33), dtype=bool)
        self.mask[4:18, 5:24] = True
        self.key = MaskKey.from_mask(.25, self.mask)
        self.brush = BrushMask((self.key,))

    def test_format(self):
        self.assertEqual(self.key.data, zlib.compress(np.packbits(self.mask.ravel()).tobytes(), 9))
        self.assertEqual(BrushMask.read(self.brush.document()), self.brush)
        first, second = self.key.mask(), self.key.mask()
        np.testing.assert_array_equal(first, self.mask)
        self.assertFalse(first.flags.writeable)
        self.assertFalse(np.shares_memory(first, second))
        self.assertEqual(self.brush.data_bytes, len(self.key.data))
        self.brush.validate()
        self.assertTrue(self.brush._valid)

    def test_invalid_keys(self):
        for key in (replace(self.key, data=zlib.compress(b'x')), replace(self.key, data=zlib.compress(b'x'*1000000)),
                    replace(self.key, data=self.key.data[:-1]), replace(self.key, data=self.key.data+b'extra'),
                    replace(self.key, time=float('nan')), replace(self.key, time=True), replace(self.key, time=-1),
                    replace(self.key, width=MIN_SIDE-1), replace(self.key, height=MAX_SIDE+1),
                    replace(self.key, width=24.0), replace(self.key, data='bad')):
            with self.subTest(key=key):
                with self.assertRaises(ValueError): key.validate()

    def test_time_must_fit_a_finite_float(self):
        for time in (10**400, float('inf'), float('-inf'), float('nan')):
            with self.subTest(time=time):
                with self.assertRaises(ValueError): replace(self.key, time=time).validate()
                document = self.brush.document()
                document['keyframes'][0]['time'] = time
                with self.assertRaises(ValueError): BrushMask.read(document)
        replace(self.key, time=10**300).validate()

    def test_invalid_brush(self):
        for brush in (BrushMask(()), BrushMask((self.key,)*2),
                      BrushMask((self.key, replace(self.key, time=0))),
                      BrushMask((self.key, replace(self.key, time=self.key.time+5e-7))),
                      BrushMask((self.key,)*(MAX_KEYFRAMES+1)), BrushMask((self.key,), 'other'),
                      BrushMask((replace(self.key, data=b'x'*(MAX_MASK_BYTES+1)),))):
            with self.assertRaises(ValueError): brush.validate()
        for change in ({'extra': 1}, {'tracker': None}, {'keyframes': None}):
            with self.assertRaises(ValueError): BrushMask.read(dict(self.brush.document(), **change))
        for data in ('!!!', 'é', 12):
            document = self.brush.document()
            document['keyframes'][0]['data'] = data
            with self.assertRaises(ValueError): BrushMask.read(document)

    def test_limits_checked_before_inflating(self):
        brush = BrushMask((replace(self.key, data=b'x'*(MAX_MASK_BYTES+1)),))
        with mock.patch.object(MaskKey, '_inflate', side_effect=AssertionError('inflated')):
            with self.assertRaises(ValueError): brush.validate()
        keys = tuple(replace(self.key, time=i) for i in range(MAX_KEYFRAMES))
        BrushMask(keys).validate()
        for side in (MIN_SIDE, MAX_SIDE):
            MaskKey.from_mask(0, np.zeros((side, side), bool)).validate()

    def test_resize_and_index(self):
        source = np.array([[0, 1], [1, 0]], bool)
        np.testing.assert_array_equal(resize_mask(source, 4, 4), np.repeat(np.repeat(source, 2, 0), 2, 1))
        np.testing.assert_array_equal(resize_mask(source, 1, 1), [[False]])
        self.assertEqual(resize_mask(source, 3, 5).dtype, bool)
        self.assertEqual(index_of(1.1, 1., 30., 10), 3)
        self.assertEqual(index_of(1., 1., 30., 10), 0)
        self.assertIsNone(index_of(0., 1., 30., 10))
        self.assertIsNone(index_of(2., 1., 30., 10))

    def test_settings(self):
        default = TraceSettings()
        expected = dict(points=600, mode='Outline', min_length=.02, smoothing=0., fill_holes=True,
                        mirror=False, crop=[0., 0., 1., 1.], mask=dict(kind='threshold', threshold=.5, invert=False),
                        work_size=360, max_strokes=8, simplify=.5)
        self.assertEqual(default.document(), expected)
        for settings in (default, replace(default, brush=self.brush)):
            self.assertEqual(TraceSettings.read(settings.document()), settings)
        for settings in (replace(default, brush=self.brush, threshold=.6), replace(default, brush=self.brush, invert=True)):
            with self.assertRaises(ValueError): settings.validate()

    def test_equivalent_bakes(self):
        frames = moving_shapes(5)
        frames[2] = ring(96, 64)
        for crop in ((0., 0., 1., 1.), (.1, .1, .9, .9)):
            for fill in (False, True):
                settings = TraceSettings(points=64, max_strokes=4, crop=crop, fill_holes=fill)
                raw = replace(settings, crop=(0., 0., 1., 1.), fill_holes=False)
                masks = [frame_mask(frame, raw) for frame in frames]
                first = bake_frames(frames, 30., settings)
                second = bake_frames(frames, 30., replace(settings, brush=self.brush), masks=masks)
                self.assertEqual(first.vertices, second.vertices)
                self.assertEqual(first.edges, second.edges)
                self.assertEqual(first.animation.data, second.animation.data)

    def test_mask_refusals(self):
        frames = moving_shapes(2)
        plain = TraceSettings(points=64, max_strokes=2)
        brush = replace(plain, brush=self.brush)
        for settings, masks in ((plain, [frames[0]]*2), (brush, None), (brush, [frames[0]])):
            with self.assertRaises(ValueError): bake_frames(frames, 30., settings, masks=masks)
        for mask in (None, np.zeros((2, 2)), np.zeros((64, 96, 1))):
            with self.assertRaises(ValueError): frame_strokes(frames[0], brush, mask)
        with self.assertRaisesRegex(ValueError, 'paint the mask'):
            bake_frames(frames, 30., brush, masks=[np.zeros_like(f, bool) for f in frames])

    def test_scenes_and_history(self):
        self.assertGreaterEqual(SCENE_VERSION, SMART_TRACK_VERSION)
        self.assertEqual(SMART_TRACK_VERSION, BRUSH_MASK_VERSION+1)
        self.assertEqual(BRUSH_MASK_VERSION, VIDEO_TRACE_VERSION+1)
        frames = moving_shapes()
        plain = TraceSettings(points=64, max_strokes=2)
        model = bake_frames(frames, 30., plain)
        for brush in (None, self.brush, replace(self.brush, tracker='sam2-half'), replace(self.brush, tracker='sam2-full')):
            clear_cache()
            settings = replace(plain, brush=brush)
            trace = make_trace('', 'test.mp4', 0, '', 0., 1., 30., settings, model)
            state = Settings(shapes=(Shape(solid=VIDEO_TRACE_OBJECT, trace=trace),))
            document = scene_document(state, 'drawing', '')
            self.assertEqual(document['version'], SCENE_VERSION)
            if brush:
                payloads = heavy_payloads(SimpleNamespace(settings=state))
                self.assertEqual(payloads[id(brush)], brush.data_bytes)
                self.assertIn(id(trace.model), payloads)
                for parked in (False, True):
                    old = copy.deepcopy(document)
                    old = downgrade(old, BRUSH_MASK_VERSION-1)
                    if parked:
                        shape = old['shapes'][0]
                        shape['solid'] = 'Cube'
                        shape['parked'] = dict(trace=shape.pop('trace'))
                    with self.assertRaisesRegex(ValueError, f'Video trace brush masks require scene version {BRUSH_MASK_VERSION}.'):
                        scene_from_document(old)
                if brush.tracker != 'flow':
                    for parked in (False, True):
                        old = copy.deepcopy(document)
                        old = downgrade(old, SMART_TRACK_VERSION-1)
                        if parked:
                            shape = old['shapes'][0]
                            shape['solid'] = 'Cube'
                            shape['parked'] = dict(trace=shape.pop('trace'))
                        with self.assertRaisesRegex(ValueError, f'Smart-tracked video traces require scene version {SMART_TRACK_VERSION}.'):
                            scene_from_document(old)
                else:
                    document = downgrade(document, BRUSH_MASK_VERSION)
            else:
                document = downgrade(document, VIDEO_TRACE_VERSION)
            with tempfile.TemporaryDirectory() as root:
                root = Path(root)
                folder, store = root/'bakes', root/'store'
                folder.mkdir()
                store.mkdir()
                write_bake(folder, trace.model)
                with mock.patch('phosphor.engine.video_trace.store_dir', return_value=store):
                    restored, _, _ = scene_from_document(document, bake_folders=(folder,))
                self.assertEqual(restored, state)
            clear_cache()
