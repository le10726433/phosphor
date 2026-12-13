"""Video trace recipe/document and content-addressed bake store (VT1)."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

from phosphor.engine.model_animation import ModelAnimation
from phosphor.engine.model_object import Model
from phosphor.engine.trace_geometry import TraceSettings
from phosphor.engine.video_trace import (
    BAKE_SUFFIX, VideoTrace, attach, bake_key, cache_size, clear_cache, find_bake, make_trace,
    read_bake, save_bakes, traces_folder, with_bake, write_bake,
)

POINTS = 64
SETTINGS = TraceSettings(points=POINTS, max_strokes=1)
def bake(name='clip', edited_frame=None):
    """A 3-frame bake: a unit-circle stroke moving 0.01 in x per frame, z = 0."""
    angle = np.arange(POINTS) / POINTS * 2 * np.pi
    base = np.stack([.5 * np.cos(angle), .5 * np.sin(angle), np.zeros(POINTS)], axis=1)
    frames = np.stack([base + (0.01 * i, 0., 0.) for i in range(3)])
    if edited_frame is not None:
        frames[edited_frame, :, 1] *= .9
    animation = ModelAnimation.from_frames(frames, 30., 2/30)
    assert animation.count == 3
    vertices = tuple(tuple(float(x) for x in v) for v in frames[0])
    edges = tuple((i, i + 1) for i in range(POINTS - 1)) + ((0, POINTS - 1),)
    return Model(name, vertices, edges, animation)


def sample_trace(name='clip.mp4'):
    return make_trace('C:/videos/clip.mp4', name, 4096, 'b' * 64, 0., 1., 30., SETTINGS,
                      bake('clip'))


class VideoTraceTest(unittest.TestCase):
    def setUp(self):
        clear_cache()

    def tearDown(self):
        clear_cache()

    def test_key_stable(self):
        self.assertEqual(bake_key(bake()), bake_key(bake()))
        self.assertNotEqual(bake_key(bake()), bake_key(bake(edited_frame=1)))

    def test_document_round_trip(self):
        trace = sample_trace()
        value = trace.document()
        self.assertNotIn('animation', json.dumps(value))
        read = VideoTrace.read(value)
        self.assertEqual(read, replace(trace, model=replace(trace.model, animation=None)))
        self.assertEqual(read.key, trace.key)
        self.assertEqual(read.model.vertices, trace.model.vertices)
        self.assertEqual(read.model.edges, trace.model.edges)

    def test_read_rejects(self):
        trace = sample_trace()

        def extra_key(value):
            value['extra'] = 1

        def bad_fingerprint(value):
            value['source']['fingerprint'] = 'not-a-fingerprint'

        def too_long(value):
            value['end'] = value['start'] + 61.

        def too_fast(value):
            value['fps'] = 60.

        def tilted(value):
            value['still']['vertices'][0][2] = .1

        def short(value):
            value['still']['vertices'] = value['still']['vertices'][:POINTS - 1]

        for label, change in (('extra key', extra_key), ('fingerprint', bad_fingerprint),
                              ('61 seconds', too_long), ('60 fps', too_fast),
                              ('z != 0', tilted), ('63 vertices', short)):
            with self.subTest(label):
                value = trace.document()
                change(value)
                with self.assertRaises(ValueError):
                    VideoTrace.read(value)

    def test_write_read_find(self):
        model = bake()
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            folder, empty = root / 'bakes', root / 'empty'
            empty.mkdir()
            key = write_bake(folder, model)
            self.assertEqual(key, bake_key(model))
            path = folder / (key + BAKE_SUFFIX)
            self.assertTrue(path.is_file())
            self.assertEqual(read_bake(path, key), model)
            clear_cache()
            self.assertEqual(find_bake(key, [None, empty, folder]), model)
            self.assertIsNone(find_bake('0' * 64, [folder]))
            broken = '1' * 64
            (folder / (broken + BAKE_SUFFIX)).write_text('{"format":', encoding='utf-8')
            clear_cache()
            self.assertIsNone(find_bake(broken, [folder]))

    def test_key_mismatch(self):
        model = bake()
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            key = write_bake(folder, model)
            other = 'f' * 64
            target = folder / (other + BAKE_SUFFIX)
            target.write_bytes((folder / (key + BAKE_SUFFIX)).read_bytes())
            clear_cache()
            with self.assertRaises(ValueError):
                read_bake(target, other)
            self.assertIsNone(find_bake(other, [folder]))

    def test_attach(self):
        trace = sample_trace()
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            self.assertEqual(save_bakes([trace], folder), 1)
            clear_cache()
            read = VideoTrace.read(trace.document())
            self.assertTrue(read.missing_bake)
            attached = attach(read, [folder])
            self.assertFalse(attached.missing_bake)
            self.assertEqual(attached, trace)
            self.assertIs(attach(trace, [None]), trace)
            clear_cache()
            notices = []
            missing = attach(read, [None], notices)
            self.assertTrue(missing.missing_bake)
            self.assertEqual(len(notices), 1)
            self.assertIn(trace.name, notices[0])

    def test_with_bake_mismatch(self):
        with self.assertRaisesRegex(ValueError, 'does not match'):
            with_bake(sample_trace(), bake('clip', edited_frame=1))

    def test_traces_folder(self):
        self.assertEqual(traces_folder('a/song.project.json'), Path('a') / 'song traces')
        self.assertEqual(traces_folder('a/scene.json'), Path('a') / 'scene traces')

    def test_save_bakes_counts(self):
        trace = sample_trace()
        missing = replace(trace, model=replace(trace.model, animation=None))
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            self.assertEqual(save_bakes([trace, missing], folder), 1)
            self.assertEqual(len(list(folder.glob('*' + BAKE_SUFFIX))), 1)

    def test_cache_bound(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            keys = [write_bake(folder, bake(f'clip{i}')) for i in range(17)]
            self.assertEqual(cache_size(), 16)
            self.assertIsNone(find_bake(keys[0], []))
            self.assertIsNotNone(find_bake(keys[-1], []))


if __name__ == '__main__':
    unittest.main()
