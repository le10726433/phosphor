"""Batch recipes, child tracking, progress resets and result landing."""
from dataclasses import dataclass, replace
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from phosphor.engine import trace_bake as tb, trace_batch as batch
from phosphor.engine.trace_geometry import TraceSettings, max_points
from phosphor.engine.trace_mask import BrushMask, MaskKey
from phosphor.engine.video_decode import frame_total
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT, VideoTrace


@dataclass(frozen=True)
class Shape:
    solid: str = VIDEO_TRACE_OBJECT
    trace: object = None


class BatchTests(unittest.TestCase):
    def trace(self, path='source.avi', **values):
        trace = VideoTrace(str(path), 'source.avi', 10, 'a'*64, 0., 1., 2.,
                           TraceSettings(points=64, max_strokes=2), 'b'*64, None)
        return replace(trace, **values)

    def job(self, folder, brush=False):
        settings = TraceSettings(points=64, max_strokes=2)
        if brush:
            y, x = np.ogrid[:24, :32]
            mask = (x-12)**2 + (y-12)**2 <= 36
            settings = replace(settings, brush=BrushMask((MaskKey.from_mask(0., mask),)))
        return tb.BakeJob('ffmpeg', 'source.avi', 'source.avi', 10, 'a'*64, 0., 1., 2.,
                          (32, 24), settings, None, (24, 32), str(folder))

    def test_progress_resets_and_scratch(self):
        incoming, outgoing = io.BytesIO(), io.BytesIO()
        tb._write(incoming, ('job', 'cancel', os.getpid())); incoming.seek(0)
        def run(job, progress, cancel, scratch):
            self.assertEqual(scratch, 'cancel.frames')
            for total in (10, 5):
                for done in range(total+1):
                    progress(done, total)
                    progress(done, total)  # Same percentage is still suppressed.
            return 'result'
        with patch.object(tb, 'run_job', side_effect=run):
            tb.worker_main(incoming, outgoing)
        outgoing.seek(0)
        expected = [('progress', i, n) for n in (10, 5) for i in range(n+1)]
        self.assertEqual([tb._read(outgoing) for _ in expected], expected)
        self.assertEqual(tb._read(outgoing), ('done', 'result'))

    def test_run_job_brush_masks(self):
        frames = np.zeros((3, 24, 32), np.uint8)
        masks = [np.zeros((24, 32), bool) for _ in frames]
        for mask in masks: mask[5:18, 7:25] = True
        with tempfile.TemporaryDirectory() as folder:
            job = self.job(folder, brush=True)
            with patch('phosphor.engine.video_decode.decode_frames', return_value=frames), \
                    patch.object(batch, 'tracked_masks', return_value=masks) as track:
                trace = tb.run_job(job, scratch=folder)
                track.assert_called_once_with(job, folder, progress=None, cancel=None)
                track.reset_mock()
                packed = tuple(np.packbits(m.ravel()).tobytes() for m in masks)
                given = tb.run_job(replace(job, masks=packed))
                track.assert_not_called()
            np.testing.assert_array_equal(trace.model.animation.frames, given.model.animation.frames)

    def test_tracked_masks_and_cache_cleanup(self):
        try:
            import cv2
        except ImportError:
            self.skipTest('OpenCV not installed')
        from phosphor.engine.trace_session import FrameCache
        from phosphor.engine.trace_track import TrackCancelled
        caches = []
        def cache(*args, **kwargs):
            result = FrameCache(*args, **kwargs); caches.append(result); return result
        def decode(*args, out, sink, pix_fmt, **kwargs):
            self.assertEqual(pix_fmt, 'rgb24')
            y, x = np.ogrid[:24, :32]
            for i in range(len(out)):
                out[i] = (((x-12-i)**2 + (y-12)**2 <= 36)*255).astype(np.uint8)[..., None]
                sink(i)
        with tempfile.TemporaryDirectory() as folder:
            job = self.job(folder, brush=True)
            progress = []
            with patch.object(batch, 'decode_frames', side_effect=decode), \
                    patch('phosphor.engine.trace_session.FrameCache', side_effect=cache):
                masks = batch.tracked_masks(job, folder, progress=lambda *p: progress.append(p))
                self.assertEqual(len(masks), frame_total(job.start, job.end, job.fps))
                self.assertTrue(all(m.shape == (24, 32) and m.dtype == bool for m in masks))
                np.testing.assert_array_equal(masks[0], job.settings.brush.keyframes[0].mask())
                self.assertTrue(progress)
                self.assertIsNone(caches[-1].data)
                self.assertFalse(Path(caches[-1].path).exists())
                with patch('phosphor.engine.trace_session.TraceSession.track', side_effect=TrackCancelled):
                    with self.assertRaisesRegex(ValueError, 'Trace cancelled.'):
                        batch.tracked_masks(job, folder)
                self.assertFalse(Path(caches[-1].path).exists())
                with patch.object(batch, 'decode_frames', side_effect=ValueError('decode failed')):
                    with self.assertRaisesRegex(ValueError, 'decode failed'):
                        batch.tracked_masks(job, folder)
                self.assertFalse(Path(caches[-1].path).exists())
            unknown = replace(job.settings.brush, tracker='future')
            with self.assertRaisesRegex(ValueError, 'This trace uses the future tracker, which batch rebake cannot run.'):
                batch.tracked_masks(replace(job, settings=replace(job.settings, brush=unknown)), folder)

    def test_scratch_cleanup_after_child_failure(self):
        real_popen = subprocess.Popen
        code = '''
import sys
from pathlib import Path
from phosphor.engine import trace_bake as tb
job, cancel, parent = tb._read(sys.stdin.buffer)
folder = Path(cancel + '.frames')
folder.mkdir()
(folder / 'cache').write_bytes(b'frames')
tb._write(sys.stdout.buffer, ('error', 'test failure'))
'''
        def spawn(command, **options):
            return real_popen([sys.executable, '-c', code], **options)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(tb.tempfile, 'gettempdir', return_value=folder), \
                    patch.object(tb.subprocess, 'Popen', side_effect=spawn):
                with self.assertRaisesRegex(ValueError, 'test failure'):
                    tb.bake_in_process(self.job(folder))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_smart_tracked_masks_and_missing_models(self):
        try: import cv2  # noqa: F401  (trace_ai and trace_session import it)
        except ImportError: self.skipTest('OpenCV not installed')
        from phosphor.engine import trace_ai
        from phosphor.engine.trace_session import FrameCache
        caches, parts, segments = [], [], []
        def cache(*args, **kwargs):
            result = FrameCache(*args, **kwargs); caches.append(result); return result
        def decode(*args, out, sink, **kwargs):
            for i in range(len(out)):
                out[i] = i
                sink(i)
        class Segmenter:
            def tracker(inner, part):
                parts.append(part)
                return inner

            def track_segment(inner, rgb_at, count, a, mask_a, b, mask_b,
                              cancel=None, pace=None, emit=None):
                segments.append((a, b))
                for i in range(0 if a is None else a+1, count if b is None else b):
                    np.testing.assert_array_equal(rgb_at(i), np.full((24, 32, 3), i, np.uint8))
                    emit(i, mask_a if a is not None else mask_b, 1.)
                    if pace: pace()
        with tempfile.TemporaryDirectory() as folder:
            job = self.job(folder, brush=True)
            key = job.settings.brush.keyframes[0]
            brush = replace(job.settings.brush, tracker='sam2-full',
                            keyframes=(key, replace(key, time=1.)))
            job = replace(job, end=2., settings=replace(job.settings, brush=brush))
            with patch.object(trace_ai, 'runtime_available', return_value=True), \
                    patch.object(trace_ai, 'installed', return_value=True) as installed, \
                    patch.object(trace_ai, 'Segmenter', Segmenter), \
                    patch.object(trace_ai, 'download', side_effect=AssertionError('batch download')), \
                    patch.object(trace_ai, 'start_download', side_effect=AssertionError('batch download')), \
                    patch.object(batch, 'decode_frames', side_effect=decode) as decoded, \
                    patch('phosphor.engine.trace_session.FrameCache', side_effect=cache):
                masks = batch.tracked_masks(job, folder)
                installed.assert_called_once_with(('track-full',))
                self.assertEqual(parts, ['track-full'])
                self.assertIn((0, 2), segments)
                self.assertIn((2, None), segments)
                self.assertEqual(len(masks), frame_total(job.start, job.end, job.fps))
                for mask in masks: np.testing.assert_array_equal(mask, key.mask())
                self.assertIsNone(caches[-1].data)
                self.assertFalse(Path(caches[-1].path).exists())
                decoded.reset_mock()
                installed.return_value = False
                with self.assertRaisesRegex(ValueError, 'Smart track models not downloaded') as raised:
                    batch.tracked_masks(job, folder)
                self.assertEqual(str(raised.exception),
                    'Smart track models not downloaded (open it in the Video Tracer to get them)')
                decoded.assert_not_called()

    def test_items_selection_and_identity(self):
        a, b = self.trace(), self.trace('other.avi')
        equal = replace(a)
        shapes = (Shape(trace=a), Shape('Circle', b), Shape(trace=b), Shape(trace=a), Shape(trace=equal))
        items = batch.batch_items(shapes)
        self.assertEqual([i.rows for i in items], [(0, 3), (2,), (4,)])
        self.assertIs(items[0].trace, a)
        self.assertEqual(items[0].reason, '')
        self.assertEqual(batch.batch_items(shapes, (3,))[0].rows, (0, 3))
        self.assertEqual([i.rows for i in batch.batch_items(shapes, (1,))], [(0, 3), (2,), (4,)])
        self.assertEqual([i.rows for i in batch.batch_items(shapes, (4, 2))], [(2,), (4,)])

    def test_skip_reasons_and_precedence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'video'; path.touch()
            trace = self.trace(path)
            good = lambda p: trace.fingerprint
            self.assertEqual(batch.skip_reason(trace, fingerprint=good), '')
            for missing in ('', str(Path(folder)/'gone'), folder):
                self.assertEqual(batch.skip_reason(replace(trace, path=missing), opencv=False, busy=(trace,)), 'video not found')
            self.assertEqual(batch.skip_reason(trace, fingerprint=lambda p: 'changed', busy=(trace,)), 'the video file changed')
            with patch('phosphor.engine.audio_clips.fingerprint', return_value=trace.fingerprint):
                self.assertEqual(batch.skip_reason(trace), '')
            def failed(p): raise OSError('missing')
            self.assertEqual(batch.skip_reason(trace, fingerprint=failed), 'video not found')
            self.assertEqual(batch.skip_reason(replace(trace, fingerprint=''), fingerprint=failed), '')
            brush = replace(trace, settings=self.job(folder, brush=True).settings)
            self.assertEqual(batch.skip_reason(brush, opencv=False, busy=(brush,), fingerprint=good), 'needs OpenCV')
            self.assertEqual(batch.skip_reason(brush, busy=(brush,), fingerprint=good), 'open in the Video Tracer')
            self.assertEqual(batch.skip_reason(brush, busy=(replace(brush),), fingerprint=good), '')
            unknown = replace(brush, settings=replace(brush.settings, brush=replace(brush.settings.brush, tracker='future')))
            self.assertEqual(batch.skip_reason(unknown, fingerprint=good), 'uses the future tracker')

    def test_smart_skip_reasons(self):
        try: import cv2  # noqa: F401  (trace_ai and trace_session import it)
        except ImportError: self.skipTest('OpenCV not installed')
        from phosphor.engine import trace_ai
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'video'; path.touch()
            trace = self.trace(path, settings=self.job(folder, brush=True).settings)
            with patch.object(trace_ai, 'runtime_available', return_value=False) as runtime, \
                    patch.object(trace_ai, 'installed', return_value=False) as installed:
                for tracker, part in (('sam2-half', 'track-half'), ('sam2-full', 'track-full')):
                    with self.subTest(tracker=tracker):
                        smart = replace(trace, settings=replace(trace.settings,
                            brush=replace(trace.settings.brush, tracker=tracker)))
                        kwargs = dict(fingerprint=lambda p: trace.fingerprint)
                        runtime.return_value = False
                        installed.reset_mock(); installed.return_value = False
                        self.assertEqual(batch.skip_reason(smart, **kwargs), 'needs the AI pack (Smart track)')
                        installed.assert_not_called()
                        runtime.return_value = True
                        self.assertEqual(batch.skip_reason(smart, **kwargs),
                            'Smart track models not downloaded (open it in the Video Tracer to get them)')
                        installed.assert_called_once_with((part,))
                        installed.return_value = True
                        self.assertEqual(batch.skip_reason(smart, **kwargs), '')
                        installed.assert_called_with((part,))
                        self.assertEqual(batch.skip_reason(smart, opencv=False, busy=(smart,), **kwargs), 'needs OpenCV')
                        self.assertEqual(batch.skip_reason(smart, busy=(smart,), **kwargs), 'open in the Video Tracer')

    def test_settings(self):
        try:
            from phosphor.engine import trace_budget as budget
        except ImportError:
            budget = ModuleType('phosphor.engine.trace_budget')
            budget.smoothing_value = lambda preset, fps: fps/120
            budget.auto_points = lambda rate, hz, frames, strokes: 256
        with patch.dict(sys.modules, {'phosphor.engine.trace_budget': budget}):
            trace = self.trace(fps=24.)
            self.assertEqual(batch.batch_settings(trace), trace.settings)
            self.assertEqual(batch.batch_settings(trace, smoothing='Light').smoothing,
                             budget.smoothing_value('Light', trace.fps))
            note = SimpleNamespace(top_hz=523.)
            auto = batch.batch_settings(trace, detail='auto', sample_rate=96000, note_range=note)
            self.assertEqual(auto.points, budget.auto_points(96000, note.top_hz, frame_total(0., 1., 24.), 2))
            self.assertEqual(batch.batch_settings(trace, detail=128).points, 128)
            long = replace(trace, end=60., fps=30.)
            with self.assertRaisesRegex(ValueError, 'At this length a trace holds at most'):
                batch.batch_settings(long, detail=max_points(frame_total(0., 60., 30.))+1)
            with self.assertRaisesRegex(ValueError, 'Trace smoothing'):
                batch.batch_settings(replace(trace, settings=replace(trace.settings, smoothing=-1)))

    def test_batch_job(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.avi'; path.write_bytes(b'video')
            trace = self.trace(path)
            job = batch.batch_job(trace, trace.settings, Path('ffmpeg'), Path(folder), SimpleNamespace(width=640, height=480))
            self.assertEqual(job, tb.BakeJob('ffmpeg', str(path), 'source.avi', 5, trace.fingerprint,
                0., 1., 2., (360, 270), trace.settings, None, (270, 360), folder))

    def test_land_identity_then_equality(self):
        original = self.trace()
        equal = replace(original)
        new = self.trace('rebaked.avi')
        missing = self.trace('missing.avi')
        shapes = (Shape(trace=original), Shape(trace=original), Shape(trace=equal), Shape('Circle', original))
        landed, count, gone = batch.land(shapes, [(original, new), (missing, new)])
        self.assertEqual(count, 2)
        self.assertIs(landed[0].trace, new); self.assertIs(landed[1].trace, new)
        self.assertIs(landed[2].trace, equal); self.assertIs(landed[3].trace, original)
        self.assertIs(gone[0], missing)
        landed, count, gone = batch.land((Shape(trace=equal), Shape(trace=equal)), [(original, new)])
        self.assertEqual((count, gone), (2, ()))
        self.assertTrue(all(shape.trace is new for shape in landed))
