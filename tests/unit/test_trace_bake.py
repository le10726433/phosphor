"""Bake body parity, private framing, child errors and cancellation."""
import io
from functools import wraps
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np
from phosphor.engine import trace_bake as tb
from phosphor.engine.trace_geometry import TraceSettings, bake_frames
from phosphor.engine.video_decode import frame_total


def guarded_child_test(test):
    @wraps(test)
    def guarded(self):
        errors = []
        def run():
            try:
                test(self)
            except BaseException as error:
                errors.append((error, error.__traceback__))
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(60)
        self.assertFalse(thread.is_alive(), 'Real-child bake did not finish within 60 s')
        if errors:
            error, traceback = errors[0]
            raise error.with_traceback(traceback)
    return guarded


class BakeTests(unittest.TestCase):
    def job(self, folder, path='missing.avi'):
        return tb.BakeJob('ffmpeg', str(path), 'test.avi', 10, 'a'*64, 0., 1., 2.,
                          (32, 24), TraceSettings(points=64, max_strokes=2), None, (24, 32), str(folder))

    def test_framing(self):
        stream = io.BytesIO()
        for value in [('progress', 1, 10), ('error', 'broken')]: tb._write(stream, value)
        stream.seek(0)
        self.assertEqual(tb._read(stream), ('progress', 1, 10))
        self.assertEqual(tb._read(stream), ('error', 'broken'))
        with self.assertRaises(EOFError): tb._read(stream)
        with self.assertRaises(EOFError): tb._read(io.BytesIO(b'123'))

    def test_body_matches_geometry(self):
        frames = np.zeros((2, 24, 32), np.uint8); frames[:, 5:18, 7:25] = 255
        with tempfile.TemporaryDirectory() as folder:
            job = self.job(folder)
            expected = bake_frames(frames, job.fps, job.settings, name='test')
            with patch('phosphor.engine.video_decode.decode_frames', return_value=frames): trace = tb.run_job(job)
            np.testing.assert_array_equal(trace.model.animation.frames, expected.animation.frames)
            self.assertTrue(list(Path(folder).glob('*.phtrace')))

    @guarded_child_test
    def test_child_error_and_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            job = self.job(folder)
            job = tb.BakeJob(**{**job.__dict__, 'ffmpeg': 'nonexistent-phosphor-ffmpeg'})
            with self.assertRaises(ValueError): tb.bake_in_process(job)
            pids = []
            def progress(*args): pass
            progress.started = pids.append
            children = []
            real_popen = subprocess.Popen
            def spawn(*args, **kwargs):
                child = real_popen(*args, **kwargs); children.append(child); return child
            with patch.object(tb.subprocess, 'Popen', side_effect=spawn):
                with self.assertRaisesRegex(ValueError, 'Trace cancelled'):
                    tb.bake_in_process(job, progress=progress, cancel=lambda: True)
            self.assertEqual(len(pids), 1)
            self.assertNotEqual(pids[0], os.getpid())
            self.assertIsNotNone(children[0].poll())

    def test_worker_error_message(self):
        incoming, outgoing = io.BytesIO(), io.BytesIO()
        tb._write(incoming, ('invalid job', 'unused-cancel-path', os.getppid())); incoming.seek(0)
        tb.worker_main(incoming, outgoing)
        outgoing.seek(0)
        message = tb._read(outgoing)
        self.assertEqual(message[0], 'error')
        self.assertIn('ffmpeg', message[1])

    def test_eof_does_not_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            incoming, outgoing = io.BytesIO(), io.BytesIO()
            tb._write(incoming, ('job', str(Path(folder)/'cancel'), os.getppid()))
            incoming.seek(0)
            def run(job, progress, cancel, scratch=None):
                self.assertEqual(incoming.read(), b'')
                incoming.close()
                self.assertFalse(cancel())
                return 'result'
            with patch.object(tb, 'run_job', side_effect=run): tb.worker_main(incoming, outgoing)
            outgoing.seek(0)
            self.assertEqual(tb._read(outgoing), ('done', 'result'))

    def test_vanished_parent_cancels(self):
        with tempfile.TemporaryDirectory() as folder:
            cancel = tb._cancel_check(str(Path(folder)/'cancel'), 0xfffffffe)
            self.assertTrue(cancel())

    def test_cancel_file_and_parent_check_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cancel'
            cancel = tb._cancel_check(str(path), os.getpid())
            with patch.object(tb.time, 'monotonic', side_effect=[0., .1, .5]):
                with patch.object(tb.os, 'getppid', return_value=os.getpid()) as parent:
                    with patch.object(tb.sys, 'platform', 'darwin'):
                        self.assertFalse(cancel())
                        self.assertFalse(cancel())
                        self.assertFalse(cancel())
                        self.assertEqual(parent.call_count, 2)
                        path.touch()
                        self.assertTrue(cancel())

    @guarded_child_test
    def test_stdout_noise_and_windowed_streams(self):
        code = '''
import os, sys
from phosphor.engine import trace_bake as tb
sys.stdin = sys.stdout = sys.stderr = None
def noisy(job, progress, cancel, scratch=None):
    print('Python noise', flush=True)
    os.write(1, b'native stdout noise')
    return 'result'
tb.run_job = noisy
tb.worker_main()
'''
        child = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            tb._write(child.stdin, ('job', 'unused-cancel-path', os.getpid()))
            child.stdin.close()
            self.assertEqual(tb._read(child.stdout), ('done', 'result'))
            child.wait(timeout=10)
            self.assertIn(b'native stdout noise', child.stderr.read())
        finally:
            if child.poll() is None: child.kill(); child.wait()
            for stream in (child.stdin, child.stdout, child.stderr): stream.close()

    @guarded_child_test
    def test_eof_collects_trailing_stderr_before_error(self):
        real_popen = subprocess.Popen
        code = "import os, sys; sys.stderr.write('trailing decoder error'); sys.stderr.flush(); os.close(1)"
        def spawn(command, **options):
            return real_popen([sys.executable, '-c', code], **options)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(tb.subprocess, 'Popen', side_effect=spawn):
                with self.assertRaisesRegex(ValueError, 'trailing decoder error'):
                    tb.bake_in_process(self.job(folder))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg not on PATH; real child decode skipped')
    @guarded_child_test
    def test_cancel_reaps_ffmpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'long.avi'
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
                'testsrc=size=32x24:rate=2', '-t', '60', '-c:v', 'mjpeg', '-threads', '1', str(path)],
                check=True, creationflags=tb._NO_WINDOW, timeout=60)
            job = tb.BakeJob(**{**self.job(folder, path).__dict__, 'end': 60.})
            pid_file = Path(folder)/'ffmpeg.pid'
            # This tiny launch wrapper records the actual FFmpeg PID, rather than the
            # Python worker PID. -re keeps decode alive until cancellation arrives.
            wrapper = Path(folder)/'record_decoder.py'
            wrapper.write_text('''
import os, sys
proto_in = os.fdopen(os.dup(0), 'rb')
proto_out = os.fdopen(os.dup(1), 'wb')
os.dup2(2, 1)
sys.stdout = sys.stderr
from phosphor.engine import video_decode as vd
from phosphor.engine import trace_bake as tb
original = vd.decode_frames
def decode(*args, **kwargs):
    def spawn(command, **options):
        command.insert(1, '-re')
        process = vd.subprocess.Popen(command, **options)
        with open('''+repr(str(pid_file))+''', 'w') as stream: stream.write(str(process.pid))
        return process
    return original(*args, popen=spawn, **kwargs)
vd.decode_frames = decode
tb.worker_main(proto_in, proto_out)
''', encoding='utf-8')
            code = 'exec(compile(open('+repr(str(wrapper))+', encoding="utf-8").read(), "wrapper", "exec"))'
            real_popen = subprocess.Popen
            for parent_gone in (False, True):
                with self.subTest(parent_gone=parent_gone):
                    if pid_file.exists(): pid_file.unlink()
                    if parent_gone:
                        child = real_popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        try:
                            # The wrapper's cancel check sees a parent that cannot exist.
                            tb._write(child.stdin, (job, str(Path(folder)/'cancel'), 0xfffffffe))
                            child.stdin.close()
                            message = tb._read(child.stdout)
                            while message[0] == 'progress': message = tb._read(child.stdout)
                            self.assertEqual(message, ('error', 'Trace cancelled.'))
                            child.wait(timeout=10)
                        finally:
                            if child.poll() is None: child.kill(); child.wait()
                            for stream in (child.stdin, child.stdout, child.stderr): stream.close()
                    else:
                        cancelled = threading.Event()
                        def spawn(command, **options):
                            return real_popen([sys.executable, '-c', code], **options)
                        with patch.object(tb.subprocess, 'Popen', side_effect=spawn):
                            with self.assertRaisesRegex(ValueError, 'Trace cancelled'):
                                tb.bake_in_process(job, progress=lambda *a: cancelled.set(), cancel=cancelled.is_set)
                    pid = int(pid_file.read_text())
                    if sys.platform == 'win32':
                        import ctypes
                        from ctypes import wintypes
                        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                        kernel.OpenProcess.restype = wintypes.HANDLE
                        handle = kernel.OpenProcess(0x1000, False, pid)
                        if handle:
                            status = wintypes.DWORD()
                            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                            try:
                                self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(status)))
                                self.assertNotEqual(status.value, 259, 'FFmpeg survived cancellation')
                            finally: kernel.CloseHandle(handle)
                    else:
                        with self.assertRaises(ProcessLookupError): os.kill(pid, 0)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg not on PATH; real child decode skipped')
    @guarded_child_test
    def test_real_child(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.avi'
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
                'testsrc=size=32x24:rate=2', '-t', '1', '-c:v', 'mjpeg', '-threads', '1', str(path)],
                check=True, creationflags=tb._NO_WINDOW, timeout=60)
            real_popen = subprocess.Popen
            def spawn(command, **options):
                command[-1] = command[-1].replace('; worker_main()', '''
from phosphor.engine import trace_bake as tb
original = tb.run_job
def noisy(*args, **kwargs):
    import os
    print('noise before baking', flush=True)
    os.write(1, b'native noise before baking')
    return original(*args, **kwargs)
tb.run_job = noisy
worker_main()
''')
                return real_popen(command, **options)
            with patch.object(tb.subprocess, 'Popen', side_effect=spawn):
                trace = tb.bake_in_process(self.job(folder, path))
            self.assertEqual(trace.model.animation.count, frame_total(0., 1., 2.))  # Both ends included.
