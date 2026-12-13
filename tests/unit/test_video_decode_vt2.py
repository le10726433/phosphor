"""Colour pipes, audio commands and a real FFmpeg round trip."""
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import numpy as np

from phosphor.engine import video_decode as vd
from tests.unit.test_video_decode import _FakeProcess, _FakeStream, _Result


class DecodeVT2Tests(unittest.TestCase):
    def test_extract_audio_creates_parent_and_reports_filesystem_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder)/'trace-audio'/'nested'/'clip.flac'
            def runner(command, **kwargs):
                pathlib.Path(command[-1]).write_bytes(b'audio')
                return _Result()
            vd.extract_audio('ffmpeg', 'clip', 0, 1, target, runner)
            self.assertEqual(target.read_bytes(), b'audio')
            with mock.patch.object(pathlib.Path, 'mkdir', side_effect=OSError('denied')):
                with self.assertRaisesRegex(ValueError, 'Could not extract audio.*denied'):
                    vd.extract_audio('ffmpeg', 'clip', 0, 1, target, runner)
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_colour_out_and_still(self):
        calls = []
        def popen(command, **kwargs):
            calls.append((command, kwargs))
            return _FakeProcess(_FakeStream(bytes(range(24))), _FakeStream(b''))
        with tempfile.TemporaryDirectory() as folder:
            out = np.memmap(pathlib.Path(folder)/'frames', mode='w+', dtype=np.uint8, shape=(3, 2, 4, 3))
            seen = []
            result = vd.decode_frames('ffmpeg', 'clip', 0, .25, 8, (4, 2), popen=popen,
                                      pix_fmt='rgb24', out=out, sink=lambda i: seen.append(i))
            self.assertIs(result, out)
            np.testing.assert_array_equal(out[0], out[2])
            self.assertEqual(seen, [0, 1, 2])
            del result, out
        self.assertEqual(calls[0][0], ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                         '-ss', '0.000000', '-i', 'clip', '-frames:v', '3', '-vf',
                         'fps=8,scale=4:2:flags=area', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        frame = vd.decode_still('ffmpeg', 'clip', 2, (4, 2), popen=popen)
        self.assertEqual(frame.shape, (2, 4, 3))
        self.assertEqual(calls[-1][0], ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                         '-ss', '2.000000', '-i', 'clip', '-frames:v', '1', '-vf',
                         'scale=4:2:flags=area', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        for command, kwargs in calls:
            self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(kwargs['creationflags'], vd._NO_WINDOW)

    def test_still_cancel_empty(self):
        process = _FakeProcess(_FakeStream(b''), _FakeStream(b'bad input'))
        with self.assertRaisesRegex(ValueError, 'Cancelled.'):
            vd.decode_still('ffmpeg', 'clip', 0, (4, 2), cancel=lambda: True,
                            popen=lambda *a, **k: process)
        self.assertTrue(process.killed)
        with self.assertRaisesRegex(ValueError, 'bad input'):
            vd.decode_still('ffmpeg', 'clip', 0, (4, 2), popen=lambda *a, **k:
                            _FakeProcess(_FakeStream(b''), _FakeStream(b'bad input')))

    def test_still_cancels_blocked_read(self):
        entered, killed = threading.Event(), threading.Event()
        class Blocked(_FakeStream):
            def read(self, size=-1):
                entered.set()
                killed.wait(2)
                return b''
        process = _FakeProcess(Blocked(b''), _FakeStream(b''))
        def kill():
            process.killed = True
            killed.set()
        process.kill = kill
        with self.assertRaisesRegex(ValueError, 'Cancelled.'):
            vd.decode_still('ffmpeg', 'clip', 0, (4, 2), cancel=entered.is_set,
                            popen=lambda *a, **k: process)
        self.assertTrue(killed.is_set())

    def test_audio_commands(self):
        runner = mock.Mock(return_value=_Result(stdout='{"streams":[{"index":1}]}'))
        with mock.patch.object(vd, 'ffprobe_beside', return_value='ffprobe'):
            self.assertTrue(vd.has_audio('ffmpeg', 'clip', runner))
            self.assertEqual(runner.call_args.args[0], ['ffprobe', '-v', 'error', '-select_streams',
                             'a', '-show_entries', 'stream=index', '-of', 'json', 'clip'])
            runner.return_value = _Result(stdout='{"streams":[]}')
            self.assertFalse(vd.has_audio('ffmpeg', 'clip', runner))
        with mock.patch.object(vd, 'ffprobe_beside', return_value=None):
            runner.return_value = _Result(1, stderr='  Stream #0:1: Audio: aac')
            self.assertTrue(vd.has_audio('ffmpeg', 'clip', runner))
            self.assertEqual(runner.call_args.args[0], ['ffmpeg', '-hide_banner', '-i', 'clip'])
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder)/'sound.flac'
            target.write_bytes(b'old')
            runner.return_value = _Result(1, stderr='last error text')
            with self.assertRaisesRegex(ValueError, 'last error text'):
                vd.extract_audio('ffmpeg', 'clip', 1, 3, target, runner)
            self.assertEqual(target.read_bytes(), b'old')
            command = runner.call_args.args[0]
            self.assertEqual(command[:-1], ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                             '-nostdin', '-ss', '1.000000', '-i', 'clip', '-t', '2.000000',
                             '-vn', '-ac', '2', '-c:a', 'flac'])
            self.assertEqual(pathlib.Path(command[-1]).parent, target.parent)
            self.assertFalse(pathlib.Path(command[-1]).exists())
            runner.return_value = _Result()
            vd.extract_audio('ffmpeg', 'clip', 1, 3, target, runner)
            self.assertEqual(target.read_bytes(), b'')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg was not found on PATH')
    def test_real_round_trip(self):
        import soundfile as sf
        ffmpeg = shutil.which('ffmpeg')
        with tempfile.TemporaryDirectory() as folder:
            clip, audio = pathlib.Path(folder)/'clip.mp4', pathlib.Path(folder)/'clip.flac'
            result = subprocess.run([ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
                                     '-f', 'lavfi', '-i', 'testsrc=size=96x64:rate=24:duration=1',
                                     '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                                     '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-c:a', 'aac', str(clip)],
                                    capture_output=True, stdin=subprocess.DEVNULL,
                                    creationflags=vd._NO_WINDOW, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(vd.decode_still(ffmpeg, clip, .5, (48, 32)).shape, (32, 48, 3))
            self.assertTrue(vd.has_audio(ffmpeg, clip))
            vd.extract_audio(ffmpeg, clip, .1, .8, audio)
            samples, rate = sf.read(audio)
            self.assertEqual(samples.shape[1], 2)
            self.assertGreater(len(samples), rate * .6)
