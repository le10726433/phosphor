"""Video probing and decoding: parsers, timing, command shape and fake/real FFmpeg."""
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np

from phosphor.engine import video_decode, video_export


HEADER = """ffmpeg version 7.1 Copyright (c) 2000-2024 the FFmpeg developers
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':
  Metadata:
    major_brand     : isom
  Duration: 00:01:30.50, start: 0.000000, bitrate: 4021 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1920x1080 [SAR 1:1 DAR 16:9], 4021 kb/s, 29.97 fps, 29.97 tbr, 30k tbn (default)
At least one output file must be specified
"""


class _FakeStream:
    def __init__(self, data, chunks=None):
        self._data = bytes(data)
        self._position = 0
        self._chunks = list(chunks or ())
        self.closed = False

    def read(self, size=-1):
        if self._position >= len(self._data):
            return b''
        end = len(self._data) if size is None or size < 0 else min(
            self._position + size, len(self._data))
        if self._chunks:
            end = min(end, self._position + self._chunks.pop(0))
        data = self._data[self._position:end]
        self._position = end
        return data

    def close(self):
        self.closed = True


class _FakeProcess:
    def __init__(self, stdout, stderr):
        self.stdin = None
        self.stdout = stdout
        self.stderr = stderr
        self.killed = False
        self.waited = False
        self.returncode = 0

    def kill(self):
        self.killed = True

    def wait(self):
        self.waited = True
        return self.returncode


class _Result:
    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class VideoDecodeTests(unittest.TestCase):
    def test_parse_ffprobe(self):
        text = json.dumps({'streams': [{
            'width': 1920, 'height': 1080, 'avg_frame_rate': '30000/1001',
            'r_frame_rate': '30/1', 'duration': '90.500000'}]})
        info = video_decode.parse_ffprobe(text)
        self.assertEqual((info.width, info.height), (1920, 1080))
        self.assertAlmostEqual(info.fps, 30000 / 1001)
        self.assertEqual(info.duration, 90.5)

        text = json.dumps({'streams': [{
            'width': 640, 'height': 360, 'avg_frame_rate': '0/0',
            'r_frame_rate': '24000/1001', 'duration': '10.0'}]})
        info = video_decode.parse_ffprobe(text)
        self.assertAlmostEqual(info.fps, 24000 / 1001)

        text = json.dumps({
            'streams': [{'width': 320, 'height': 240, 'avg_frame_rate': '15/1',
                         'r_frame_rate': '15/1', 'duration': 'N/A'}],
            'format': {'duration': '12.25'}})
        info = video_decode.parse_ffprobe(text)
        self.assertEqual(info.duration, 12.25)

        with self.assertRaisesRegex(ValueError, 'no video stream'):
            video_decode.parse_ffprobe(json.dumps({'streams': []}))

    def test_parse_ffmpeg_header(self):
        info = video_decode.parse_ffmpeg_header(HEADER)
        self.assertEqual((info.width, info.height), (1920, 1080))
        self.assertEqual(info.fps, 29.97)
        self.assertEqual(info.duration, 90.5)

        with self.assertRaisesRegex(ValueError, 'no video stream'):
            video_decode.parse_ffmpeg_header('Duration: 00:00:01.00, start: 0')

    def test_probe_fake_runner(self):
        payload = json.dumps({'streams': [{
            'width': 96, 'height': 64, 'avg_frame_rate': '30/1',
            'r_frame_rate': '30/1', 'duration': '4.0'}]})
        calls = []

        def ffprobe_runner(command, **kwargs):
            calls.append((command, kwargs))
            return _Result(0, stdout=payload)

        with mock.patch.object(video_decode, 'ffprobe_beside',
                               return_value='/tools/ffprobe'):
            info = video_decode.probe('ffmpeg', 'clip.mp4',
                                      runner=ffprobe_runner)
        self.assertEqual((info.width, info.height), (96, 64))
        self.assertEqual(calls[0][0][0], '/tools/ffprobe')
        self.assertEqual(calls[0][0][-1], 'clip.mp4')
        self.assertEqual(calls[0][1]['timeout'], 20)

        def header_runner(command, **kwargs):
            calls.append((command, kwargs))
            return _Result(1, stderr=HEADER)

        with mock.patch.object(video_decode, 'ffprobe_beside', return_value=None):
            info = video_decode.probe('ffmpeg', 'clip.mp4',
                                      runner=header_runner)
        self.assertEqual((info.width, info.height), (1920, 1080))
        self.assertEqual(calls[-1][0],
                         ['ffmpeg', '-hide_banner', '-i', 'clip.mp4'])

        def broken(command, **kwargs):
            raise OSError('boom')

        with mock.patch.object(video_decode, 'ffprobe_beside', return_value=None):
            with self.assertRaisesRegex(ValueError,
                                        'Could not read clip.mp4: boom'):
                video_decode.probe('ffmpeg', 'clip.mp4', runner=broken)

    def test_trace_rate_and_totals(self):
        self.assertEqual(video_decode.trace_rate(None, 60.), 30.)
        self.assertEqual(video_decode.trace_rate(None, 24.), 24.)
        self.assertEqual(video_decode.trace_rate(24., 60.), 24.)
        with self.assertRaises(ValueError):
            video_decode.trace_rate(25., 60.)
        self.assertEqual(video_decode.frame_total(0., 2., 30.), 61)
        with self.assertRaisesRegex(ValueError, 'at most 1 minute'):
            video_decode.frame_total(0., 61., 30.)
        self.assertEqual(video_decode.frame_total(0., 60., 30.), 1801)
        with self.assertRaises(ValueError):
            video_decode.frame_total(-0.1, 1., 30.)

    def test_working_size(self):
        info = video_decode.VideoInfo(1920, 1080, 30., 10.)
        self.assertEqual(video_decode.working_size(info, 360), (360, 202))
        small = video_decode.VideoInfo(100, 50, 30., 10.)
        self.assertEqual(video_decode.working_size(small, 360), (100, 50))

    def test_decode_command(self):
        command = video_decode.decode_command(
            'ffmpeg', pathlib.Path('clip.mp4'), 1.25, 16, 29.97, (48, 32))
        self.assertEqual(command, [
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-ss', '1.250000', '-i', 'clip.mp4', '-frames:v', '16',
            '-vf', 'fps=29.97,scale=48:32:flags=area',
            '-pix_fmt', 'gray', '-f', 'rawvideo', '-'])

    def test_decode_frames_fake(self):
        data = bytes([1] * 8 + [2] * 8 + [3] * 8)
        stdout = _FakeStream(data, chunks=[1, 1, 2, 4, 1, 3, 2, 4, 6])
        stderr = _FakeStream(b'')
        process = _FakeProcess(stdout, stderr)
        calls = []

        def popen(command, **kwargs):
            calls.append((command, kwargs))
            return process

        progress = []
        frames = video_decode.decode_frames(
            'ffmpeg', 'clip.mp4', 0., 0.5, 8., (4, 2),
            progress=lambda done, total: progress.append((done, total)),
            popen=popen)
        self.assertEqual(frames.shape, (5, 2, 4))
        self.assertEqual(frames.dtype, np.uint8)
        np.testing.assert_array_equal(frames[0], np.full((2, 4), 1, np.uint8))
        np.testing.assert_array_equal(frames[1], np.full((2, 4), 2, np.uint8))
        np.testing.assert_array_equal(frames[2], np.full((2, 4), 3, np.uint8))
        np.testing.assert_array_equal(frames[3], frames[2])
        np.testing.assert_array_equal(frames[4], frames[2])
        # Only frames actually read report progress; repeated padding does not.
        self.assertEqual(progress, [(1, 5), (2, 5), (3, 5)])
        self.assertTrue(stdout.closed and stderr.closed)
        self.assertTrue(process.waited)
        self.assertEqual(calls[0][0], video_decode.decode_command(
            'ffmpeg', 'clip.mp4', 0., 5, 8., (4, 2)))
        self.assertEqual(calls[0][1]['stdout'], subprocess.PIPE)
        self.assertEqual(calls[0][1]['stderr'], subprocess.PIPE)
        self.assertEqual(calls[0][1]['stdin'], subprocess.DEVNULL)
        self.assertEqual(calls[0][1]['creationflags'],
                         getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def test_decode_frames_cancel(self):
        stdout = _FakeStream(bytes([7] * 8 * 3))
        stderr = _FakeStream(b'')
        process = _FakeProcess(stdout, stderr)
        calls = {'count': 0}

        def cancel():
            calls['count'] += 1
            return calls['count'] > 1

        with self.assertRaisesRegex(ValueError, 'cancelled'):
            video_decode.decode_frames(
                'ffmpeg', 'clip.mp4', 0., 0.5, 8., (4, 2), cancel=cancel,
                popen=lambda command, **kwargs: process)
        self.assertTrue(process.killed)
        self.assertTrue(process.waited)
        self.assertTrue(stdout.closed and stderr.closed)

    def test_decode_frames_empty_reports_stderr(self):
        stdout = _FakeStream(b'')
        stderr = _FakeStream(b'clip.mp4: No such file or directory\n')
        process = _FakeProcess(stdout, stderr)
        with self.assertRaises(ValueError) as raised:
            video_decode.decode_frames(
                'ffmpeg', 'clip.mp4', 0., 0.5, 8., (4, 2),
                popen=lambda command, **kwargs: process)
        self.assertIn('No such file or directory', str(raised.exception))
        self.assertTrue(process.killed)
        self.assertTrue(process.waited)
        self.assertTrue(stdout.closed and stderr.closed)

    def test_real_ffmpeg(self):
        ffmpeg = video_export.find_ffmpeg()
        if not ffmpeg:
            self.skipTest('ffmpeg was not found')
        graph = ("color=black:s=96x64:r=30:d=4,format=gray,"
                 "geq=lum='mod(N*5\\,250)'")
        with tempfile.TemporaryDirectory() as folder:
            clip = pathlib.Path(folder) / 'clip.mp4'
            command = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
                       '-f', 'lavfi', '-i', graph,
                       '-c:v', 'libx264', '-g', '300', '-pix_fmt', 'yuv420p',
                       '-crf', '0', str(clip)]
            result = subprocess.run(
                command, capture_output=True, text=True,
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            info = video_decode.probe(ffmpeg, clip)
            self.assertEqual((info.width, info.height), (96, 64))
            self.assertAlmostEqual(info.fps, 30., places=3)
            frames = video_decode.decode_frames(
                ffmpeg, clip, 1., 1.5, 30., (48, 32))
            self.assertEqual(frames.shape, (16, 32, 48))
            self.assertEqual(frames.dtype, np.uint8)
            centre = frames[:, 16, 24]
            for k, value in enumerate(centre):
                expected = ((30 + k) * 5) % 250
                self.assertLessEqual(abs(int(value) - expected), 2,
                                     f'frame {k}: {value} != {expected}')


if __name__ == '__main__':
    unittest.main()
