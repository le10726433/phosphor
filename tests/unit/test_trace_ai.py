"""Optional AI pack storage and Qt-free tracker integration."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from phosphor.engine import trace_ai as ai, trace_track as tt
from phosphor.engine.trace_session import TraceSession
from tests.unit.test_trace_track import sequence, iou


class PackTests(unittest.TestCase):
    def test_empty_model_url_uses_default(self):
        with mock.patch.dict(os.environ, PHOSPHOR_AI_MODEL_URL=''):
            self.assertEqual(ai.model_host(), 'GitHub (le10726433/phosphor releases)')
            for part in ai.PARTS.values():
                for file in part.files:
                    self.assertEqual(part.url(file), ai.MODEL_BASE_URL.rstrip('/')+'/'+file.asset)

    def test_models_root(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ai.pack_dir(), ai.USER_DIR/'ai-models'/ai.PACK_ID)
            with mock.patch.dict(os.environ, {'PHOSPHOR_AI_MODELS': 'shared-models'}):
                self.assertEqual(ai.pack_dir(), Path('shared-models')/ai.PACK_ID)
                self.assertEqual(ai.pack_dir('explicit'), Path('explicit')/ai.PACK_ID)
            self.assertEqual(ai.pack_dir(), ai.USER_DIR/'ai-models'/ai.PACK_ID)

    def test_manifest(self):
        total = 0
        for part in ai.PARTS.values():
            self.assertEqual(len({f.path for f in part.files}), len(part.files))
            for file in part.files:
                self.assertRegex(file.sha256, r'^[0-9a-f]{64}$')
                self.assertGreater(file.size, 0)
                with mock.patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(part.url(file), ai.MODEL_BASE_URL + file.asset)
                total += file.size
        self.assertEqual(ai.DOWNLOAD_BYTES, total)
        self.assertEqual(ai.PART_BYTES, {name: sum(f.size for f in part.files)
                                        for name, part in ai.PARTS.items()})
        self.assertEqual(ai.PACK_ID, 'sam2.1-tiny-v2')
        self.assertIn('Apache License', ai.license_text())

    def test_download(self):
        data = b'model'
        part = ai.ModelPart((ai.ModelFile('model', 'asset', len(data), hashlib.sha256(data).hexdigest()),))
        parts = {'select': part, 'track-half': part}
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'PARTS', parts):
            opener = mock.Mock(side_effect=lambda url: io.BytesIO(data))
            progress = []
            ai.download(('select',), root, opener=opener, progress=lambda *v: progress.append(v))
            self.assertTrue(ai.installed(root=root))
            self.assertFalse(ai.installed(('track-half',), root))
            self.assertEqual(opener.call_count, 1)
            self.assertEqual(progress[-1], (len(data), len(data)))
            self.assertEqual(json.loads((ai.pack_dir(root)/'select/verified.json').read_text()),
                             {'pack': ai.PACK_ID, 'part': 'select', 'files': {'model': part.files[0].sha256}})
            ai.download(('select', 'track-half'), root, opener=opener,
                        progress=lambda *v: progress.append(v))
            self.assertEqual(opener.call_count, 2)
            self.assertEqual(progress[-1], (len(data), len(data)))
            self.assertTrue(ai.installed(('select', 'track-half'), root))
            ai.remove(root)
            for bad in (b'wrong', b'mode', b'models'):
                with self.assertRaisesRegex(ValueError, 'failed verification'):
                    ai.download(('select',), root, opener=lambda url: io.BytesIO(bad))
                self.assertFalse(ai.installed(root=root))
                self.assertFalse((ai.pack_dir(root)/'select.part').exists())
            with self.assertRaises(ai.DownloadCancelled):
                ai.download(('select',), root, opener=opener, cancel=lambda: True)
            self.assertFalse(ai.installed(root=root))

    def test_urls_and_precision(self):
        assets = [f.asset for p in ai.PARTS.values() for f in p.files]
        self.assertEqual(len(assets), len(set(assets)))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ai.model_host(), 'GitHub (le10726433/phosphor releases)')
        file = ai.PARTS['select'].files[0]
        for base, host in (('https://example.org/models', 'example.org'),
                           ('https://example.org/models/', 'example.org'),
                           ('file:///tmp/models/', 'this computer')):
            with mock.patch.dict(os.environ, PHOSPHOR_AI_MODEL_URL=base):
                self.assertEqual(ai.model_host(), host)
                self.assertEqual(ai.PARTS['select'].url(file), base.rstrip('/')+'/'+file.asset)
        for provider, precision in (('DmlExecutionProvider', 'half'), ('CPUExecutionProvider', 'full'),
                                    ('CoreMLExecutionProvider', 'full')):
            with mock.patch.object(ai, 'providers', return_value=[provider]):
                self.assertEqual(ai.default_precision(), precision)
        self.assertIsNone(ai.tracker_precision('flow'))
        for precision in ai.PRECISIONS:
            self.assertEqual(ai.track_part(precision), 'track-'+precision)
            self.assertEqual(ai.tracker_precision('sam2-'+precision), precision)

    def test_missing_parts(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'runtime', return_value=object()):
            segmenter = ai.Segmenter(root)
            for part in ai.PARTS:
                with self.assertRaisesRegex(ValueError, part):
                    segmenter.load(part)
            with self.assertRaisesRegex(ValueError, 'select'):
                segmenter.select(np.zeros((16, 16, 3), np.uint8), [(8, 8, True)])
            for precision in ai.PRECISIONS:
                part = ai.track_part(precision)
                with self.assertRaisesRegex(ValueError, part):
                    segmenter.tracker(part).track_segment(
                        lambda i: np.zeros((16, 16, 3), np.uint8), 2,
                        0, np.ones((16, 16), bool), None, None)

    def test_local_file_download(self):
        data = b'local graph'
        part = ai.ModelPart((ai.ModelFile('model.onnx', 'graph.onnx', len(data),
                                        hashlib.sha256(data).hexdigest()),))
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'PARTS', {'select': part}):
            source = Path(root)/'source'
            source.mkdir()
            (source/'graph.onnx').write_bytes(data)
            with mock.patch.dict(os.environ, PHOSPHOR_AI_MODEL_URL=source.as_uri()):
                ai.download(('select',), root)
            self.assertTrue(ai.installed(root=root))

    def test_rename_retries(self):
        source, target = mock.Mock(), Path('target')
        source.rename.side_effect = [PermissionError('scanning'), PermissionError('scanning'), target]
        with mock.patch.object(ai.time, 'sleep') as sleep:
            self.assertEqual(ai._rename(source, target), target)
        self.assertEqual(source.rename.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(.1)]*2)
        error = PermissionError('still scanning')
        source.rename.reset_mock(side_effect=True)
        source.rename.side_effect = error
        with mock.patch.object(ai.time, 'sleep') as sleep:
            with self.assertRaises(PermissionError) as raised:
                ai._rename(source, target)
        self.assertIs(raised.exception, error)
        self.assertEqual(source.rename.call_count, 20)
        self.assertEqual(sleep.call_args_list, [mock.call(.1)]*19)

    def test_download_restore_retries(self):
        data = b'model'
        part = ai.ModelPart((ai.ModelFile('model', 'asset', len(data), hashlib.sha256(data).hexdigest()),))
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'PARTS', {'select': part}):
            folder = ai.pack_dir(root)/'select'
            old, staging = folder.with_name('select.old'), folder.with_name('select.part')
            ai.download(('select',), root, opener=lambda url: io.BytesIO(data))
            rename = Path.rename
            refusals = 0
            def fail(path, target):
                nonlocal refusals
                if path == staging:
                    raise OSError('install failed')
                if path == old and refusals < 2:
                    refusals += 1
                    raise PermissionError('scanning fresh files')
                return rename(path, target)
            with mock.patch.object(Path, 'rename', fail), mock.patch.object(ai.time, 'sleep') as sleep, \
                    mock.patch.object(ai, 'installed', return_value=False):
                with self.assertRaisesRegex(OSError, 'install failed'):
                    ai.download(('select',), root, opener=lambda url: io.BytesIO(data))
            self.assertEqual(sleep.call_args_list, [mock.call(.1)]*2)
            self.assertTrue(ai.installed(root=root))
            self.assertFalse(old.exists())
            self.assertFalse(staging.exists())

    def test_runtime_absent(self):
        ai._runtime.cache_clear()
        try:
            with mock.patch.dict(sys.modules, {'onnxruntime': None}):
                self.assertFalse(ai.runtime_available())
                self.assertTrue(ai.runtime_error())
                with self.assertRaisesRegex(RuntimeError, 'ONNX Runtime is not installed.'):
                    ai.Segmenter()
        finally:
            ai._runtime.cache_clear()

    def test_providers(self):
        with mock.patch.object(ai, 'runtime', return_value=SimpleNamespace(
                get_available_providers=lambda: ['DmlExecutionProvider'])), mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ai.providers(), ['DmlExecutionProvider', 'CPUExecutionProvider'])
            for value, name in (('cpu', 'CPU'), ('coreml', 'CoreML'), ('dml', 'Dml')):
                with mock.patch.dict(os.environ, {'PHOSPHOR_AI_PROVIDER': value}):
                    expected = [name+'ExecutionProvider']
                    if value != 'cpu': expected.append('CPUExecutionProvider')
                    self.assertEqual(ai.providers(), expected)


class DownloadJobTests(unittest.TestCase):
    def test_running_job_must_cover_requested_parts(self):
        entered, release = threading.Event(), threading.Event()
        def download(parts, root, progress, cancel):
            entered.set()
            if not release.wait(5): raise TimeoutError('test did not release download')
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'download', download):
            job = ai.start_download(('select', 'track-half'), root)
            try:
                self.assertTrue(entered.wait(5))
                self.assertIs(ai.start_download(('select', 'track-half'), root), job)
                self.assertIs(ai.start_download(('track-half',), root), job)
                for parts in (('track-full',), ('select', 'track-full')):
                    with self.subTest(parts=parts), self.assertRaises(ValueError) as raised:
                        ai.start_download(parts, root)
                    self.assertEqual(str(raised.exception),
                                     'Another AI model download is running; wait for it to finish.')
                self.assertIs(ai.current_download(root), job)
            finally:
                release.set(); job._thread.join(5)
            self.assertIsNone(job.error)

    def test_shared_job_and_progress(self):
        entered, release = threading.Event(), threading.Event()
        def download(parts, root, progress, cancel):
            progress(37, 141)
            entered.set()
            if not release.wait(5): raise TimeoutError('test did not release download')
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'download', download):
            job = ai.start_download(('select',), root)
            try:
                self.assertTrue(entered.wait(5))
                self.assertIs(ai.start_download(('select',), Path(root)/'.'), job)
                self.assertIs(ai.current_download(root), job)
                self.assertTrue(job.running)
                self.assertEqual(job.parts, ('select',))
                self.assertFalse(job.done)
                self.assertIsNone(job.error)
                self.assertEqual(job.progress(), (37, 141))
                self.assertTrue(job._thread.daemon)
            finally:
                release.set(); job._thread.join(5)
            self.assertTrue(job.done)
            self.assertFalse(job.running)
            self.assertIsNone(job.error)
            self.assertIsNone(ai.current_download(root))

    def test_cancelled_job_releases_lock_before_next_download(self):
        entered, release = threading.Event(), threading.Event()
        waiting, next_entered = threading.Event(), threading.Event()
        lock = threading.Lock()
        class ObservedLock:
            def __enter__(self):
                if entered.is_set(): waiting.set()
                return lock.__enter__()
            def __exit__(self, *args):
                return lock.__exit__(*args)
        failure = ValueError('download failed')
        def download(parts, root, progress, cancel):
            if not entered.is_set():
                entered.set()
                if not release.wait(5): raise TimeoutError('test did not release download')
                self.assertTrue(cancel())
                raise ai.DownloadCancelled()
            next_entered.set()
            progress(4, 9)
            raise failure
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ai, 'download', download), \
                mock.patch.object(ai, '_download_lock', ObservedLock()):
            first, second = ai.start_download(('select',), root), None
            try:
                self.assertTrue(entered.wait(5))
                first.cancel()
                self.assertFalse(first.running)
                self.assertFalse(first.done)
                self.assertIsNone(ai.current_download(root))
                second = ai.start_download(('select',), root)
                self.assertIsNot(second, first)
                self.assertTrue(waiting.wait(5))
                self.assertFalse(next_entered.is_set())
                self.assertTrue(second.running)
            finally:
                release.set(); first._thread.join(5)
                if second is not None: second._thread.join(5)
            self.assertTrue(first.done)
            self.assertIsInstance(first.error, ai.DownloadCancelled)
            self.assertTrue(next_entered.is_set())
            self.assertTrue(second.done)
            self.assertIs(second.error, failure)
            self.assertEqual(second.progress(), (4, 9))
            self.assertIsNone(ai.current_download(root))


class IntegrationTests(unittest.TestCase):
    def test_explicit_part_loading(self):
        segmenter = object.__new__(ai.Segmenter)
        segmenter._lock = threading.Lock()
        segmenter._parts = {}
        def part(name):
            self.assertTrue(segmenter._lock.locked())
            segmenter._parts.setdefault(name, object())
        segmenter._part = mock.Mock(side_effect=part)
        self.assertFalse(segmenter.loaded('select'))
        segmenter.load('select')
        self.assertTrue(segmenter.loaded('select'))
        self.assertFalse(segmenter.loaded('track'))
        selected = segmenter._parts['select']
        segmenter.load('select')
        self.assertIs(segmenter._parts['select'], selected)
        segmenter.load('track')
        self.assertTrue(segmenter.loaded('track'))
        self.assertEqual(segmenter._part.call_args_list,
                         [mock.call('select'), mock.call('select'), mock.call('track')])

    def test_walk_fetches_frames_without_lock(self):
        segmenter = object.__new__(ai.Segmenter)
        segmenter._lock = threading.Lock()
        p = dict(size=16, F=1, slots=1, tpe=np.zeros((1, 64), np.float32))
        features = {name: np.zeros((1, 256, 1, 1), np.float32)
                    for name in ('feats2', 'feats2_no_mem', 'pos')}
        output = dict(ptr=np.zeros(256, np.float32), high=np.ones((1, 1, 16, 16), np.float32),
                      score=np.ones(1), iou=np.array([.75]))
        segmenter._part = mock.Mock(return_value=p)
        segmenter._encode = mock.Mock(return_value=features)
        segmenter._decode = mock.Mock(return_value=output)
        segmenter._memory = mock.Mock(return_value=[np.zeros((1, 1, 64), np.float32)]*2)
        segmenter._run = mock.Mock(side_effect=lambda p, graph, **kw:
                                   [np.zeros((16, 64), np.float32)] if graph == 'pointer_tpos'
                                   else [features['feats2']])
        fetched = []
        def rgb_at(index):
            self.assertFalse(segmenter._lock.locked())
            fetched.append(index)
            return np.zeros((16, 16, 3), np.uint8)
        results = list(segmenter._walk(rgb_at, 0, np.ones((16, 16), bool), 2, 1, lambda: None))
        self.assertEqual(fetched, [0, 1])
        self.assertEqual([index for index, mask, confidence in results], [1])

    def test_graph_protocol_and_select_cache(self):
        segmenter = object.__new__(ai.Segmenter)
        segmenter._lock = threading.Lock()
        segmenter._features = ai.OrderedDict()
        p = dict(size=16, F=1, slots=7, mean=np.zeros((1, 3, 1, 1), np.float32),
                 std=np.ones((1, 3, 1, 1), np.float32), tpe=np.arange(7*64).reshape(7, 64))
        segmenter._part = lambda name: p
        calls = []
        def run(part, graph, **inputs):
            calls.append((graph, inputs))
            if graph == 'vision_encoder':
                self.assertEqual(inputs['pixel_values'].dtype, np.float32)
                self.assertEqual(inputs['pixel_values'].shape, (1, 3, 16, 16))
                return [np.zeros((1, 256, 1, 1), np.float32)]*5
            if graph == 'mask_decoder':
                self.assertEqual(inputs['input_labels'].dtype, np.int32)
                return [None, np.ones((1, 1, 16, 16), np.float32), np.array([[.7]]),
                        np.array([[[10.]]]), np.ones((1, 1, 256), np.float32)]
            if graph == 'memory_encoder':
                self.assertIsInstance(inputs['binarize'], np.ndarray)
                self.assertEqual(inputs['binarize'].shape, ())
                self.assertEqual(inputs['object_score_logits'].shape, (1, 1))
                return [np.ones((1, 1, 64), np.float32), np.zeros((1, 1, 64), np.float32)]
            if graph == 'pointer_tpos':
                self.assertEqual(inputs['normalized_diffs'].shape, (16,))
                return [np.repeat(inputs['normalized_diffs'][:, None], 64, axis=1)]
            self.assertEqual(graph, 'memory_attention')
            self.assertEqual(inputs['memory'].shape, (71, 1, 64))
            np.testing.assert_array_equal(inputs['memory_pos'][0, 0], p['tpe'][6])
            return [np.zeros((1, 256, 1, 1), np.float32)]
        segmenter._run = run
        rgb = np.zeros((32, 48, 3), np.uint8)
        for key in (0, 1, 0, 2):
            segmenter.select(rgb, [(24, 16, True)], frame_key=key)
        self.assertEqual(sum(g == 'vision_encoder' for g, v in calls), 3)
        self.assertEqual(list(segmenter._features), [0, 2])
        segmenter.forget()
        self.assertFalse(segmenter._features)
        calls.clear()
        masks = []
        segmenter.track_segment(lambda i: rgb, 4, 0, np.ones((32, 48), bool), None, None,
                                emit=lambda i, m, c: masks.append((i, m, c)))
        self.assertEqual([i for i, m, c in masks], [1, 2, 3])
        self.assertTrue(all(m.all() and c == .7 for i, m, c in masks))
        self.assertEqual(sum(g == 'vision_encoder' for g, v in calls), 4)
        key_decode = next(v for g, v in calls if g == 'mask_decoder')
        np.testing.assert_array_equal(key_decode['input_labels'], [[[2, 3, 1]]])
        self.assertFalse(segmenter._features)

    def test_session_tracker(self):
        session = TraceSession(0., 30., 10, 96, 64)
        frames, masks = sequence(10)
        rgb = [np.repeat(f[..., None], 3, axis=2) for f in frames]
        session.set_key(0, masks[0])
        session.set_key(9, masks[9])
        seen = []
        def track(rgb_at, count, a, mask_a, b, mask_b, cancel=None, pace=None, emit=None):
            seen.append((count, a, b))
            for i in range(a+1, b):
                np.testing.assert_array_equal(rgb_at(i), rgb[i])
                emit(i, masks[3], .75)
        cache = SimpleNamespace(frame=mock.Mock(side_effect=lambda i: rgb[i]),
                                gray=mock.Mock(side_effect=AssertionError('RGB required')))
        session.track(cache, tracker=SimpleNamespace(track_segment=track))
        self.assertEqual(seen, [(10, 0, 9)])
        self.assertEqual(cache.frame.call_count, 8)
        for i in range(1, 9):
            np.testing.assert_array_equal(session.mask_at(i), masks[3])
            self.assertEqual(session.confidence[i], .75)

    def test_combine(self):
        _, masks = sequence(10)
        empty = np.zeros_like(masks[0])
        for front, back in ((masks[0], masks[1]), (masks[0], masks[9]),
                            (None, masks[1]), (masks[0], None), (None, None)):
            for cf, cb in ((.8, .3), (0., 0.)):
                if front is None:
                    expected = empty if back is None else back
                elif back is None:
                    expected = front
                else:
                    wf, wb = .6*cf, .4*cb
                    if wf+wb < 1e-6: wf, wb = .6, .4
                    union = np.count_nonzero(front | back)
                    overlap = np.count_nonzero(front & back)/union if union else 1.
                    expected = ((wf*tt.sdf(front)+wb*tt.sdf(back))/(wf+wb) < 0
                                if overlap >= .5 else (front if wf >= wb else back))
                mask, confidence = tt.combine(front, cf, back, cb, 4, 0, 10, empty)
                np.testing.assert_array_equal(mask, expected)
                self.assertEqual(confidence, max(cf, cb))

    def test_pass_order_without_runtime(self):
        segmenter = object.__new__(ai.Segmenter)
        _, masks = sequence(10)
        walks, emitted = [], []
        def walk(rgb_at, key, mask, stop, step, check, part):
            walks.append((key, stop, step))
            for i in range(key+step, stop, step):
                check()
                yield i, masks[i], .9
        segmenter._walk = walk
        segmenter.track_segment(None, 10, 0, masks[0], 9, masks[9],
                                emit=lambda i, m, c: emitted.append(i))
        self.assertEqual(walks, [(0, 9, 1), (9, 0, -1)])
        self.assertEqual(emitted, list(range(8, 0, -1)))
        with self.assertRaises(tt.TrackCancelled):
            segmenter.track_segment(None, 10, 0, masks[0], None, None, cancel=lambda: True)


class RealModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (ai.runtime_available() and ai.installed(('select', 'track-half', 'track-full'))):
            raise unittest.SkipTest('Optional ONNX Runtime and model pack are not installed.')
        cls.segmenter = ai.Segmenter()

    def test_select(self):
        frames, masks = sequence(1)
        rgb = np.repeat(frames[0][..., None], 3, axis=2)
        self.assertGreater(iou(self.segmenter.select(rgb, [(22, 32, True)]), masks[0]), .8)

    def test_track(self):
        for precision in ai.PRECISIONS:
            with self.subTest(precision=precision):
                self.check_track(self.segmenter.tracker(ai.track_part(precision)))

    def check_track(self, tracker):
        frames, masks = sequence(20)
        rgb = [np.repeat(f[..., None], 3, axis=2) for f in frames]
        results = []
        tracker.track_segment(lambda i: rgb[i], 20, 0, masks[0], None, None,
                                     emit=lambda i, m, c: results.append((i, m)))
        self.assertEqual([i for i, m in results], list(range(1, 20)))
        self.assertGreater(np.mean([iou(m, masks[i]) for i, m in results]), .8)
        results.clear()
        tracker.track_segment(lambda i: rgb[i], 3, 0, np.zeros_like(masks[0]), None, None,
                                     emit=lambda i, m, c: results.append((i, m)))
        self.assertTrue(all(not m.any() for i, m in results))
        with self.assertRaises(tt.TrackCancelled):
            tracker.track_segment(lambda i: rgb[i], 20, 0, masks[0], None, None, cancel=lambda: True)


class SessionOptionTests(unittest.TestCase):
    def test_int8_matmuls_compute_in_fp32(self):
        """ONNX Runtime 1.31's int8 MatMul fusion must not quantise activations (Smart select's accuracy)."""
        self.assertEqual(ai.SESSION_INT8_ACCURACY, ('session.qdq_matmulnbits_accuracy_level', '1'))
        seen = []
        class Options:
            def add_session_config_entry(self, key, value): seen.append((key, value))
        class Runtime:
            SessionOptions = Options
            GraphOptimizationLevel = mock.Mock(); ExecutionMode = mock.Mock()
            def InferenceSession(self, *args, **kwargs):
                session = mock.Mock(); session.get_providers.return_value = ['CPUExecutionProvider']
                return session
        with tempfile.TemporaryDirectory() as root:
            folder = ai.pack_dir(root)/'select'
            folder.mkdir(parents=True)
            (folder/'constants.json').write_text(json.dumps(dict(image_size=1024, image_mean=[0, 0, 0],
                image_std=[1, 1, 1], memory_temporal_positional_encoding=[[0.]*64]*7)), encoding='utf-8')
            with mock.patch.object(ai, 'runtime', return_value=Runtime()),                     mock.patch.object(ai, 'installed', return_value=True),                     mock.patch.object(ai, 'providers', return_value=['CPUExecutionProvider']):
                segmenter = ai.Segmenter(root)
                segmenter.load('select')
        self.assertIn(ai.SESSION_INT8_ACCURACY, seen)


if __name__ == '__main__':
    unittest.main()
