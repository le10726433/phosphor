"""Qt-free, low-priority bake subprocess and framed private pipe protocol."""
from __future__ import annotations
from dataclasses import dataclass
import os
from pathlib import Path
import pickle
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


@dataclass(frozen=True)
class BakeJob:
    ffmpeg: str
    path: str
    name: str
    size_bytes: int
    fingerprint: str
    start: float
    end: float
    fps: float
    size: tuple
    settings: TraceSettings
    masks: tuple | None
    mask_shape: tuple
    store: str


def _write(stream, value):
    data = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(struct.pack('<Q', len(data)))
    stream.write(data)
    stream.flush()


def _read(stream):
    def exact(count):
        parts = bytearray()
        while len(parts) < count:
            part = stream.read(count-len(parts))
            if not part:
                raise EOFError('Bake worker closed its message pipe.')
            parts.extend(part)
        return parts
    length, = struct.unpack('<Q', exact(8))
    return pickle.loads(exact(length))


def run_job(job, progress=None, cancel=None, scratch=None):
    import numpy as np
    from phosphor.engine.trace_geometry import bake_frames
    from phosphor.engine.video_decode import decode_frames
    from phosphor.engine import video_trace
    gray = decode_frames(job.ffmpeg, job.path, job.start, job.end, job.fps,
                         job.size, cancel=cancel, progress=progress)
    masks = None if job.masks is None else [np.unpackbits(np.frombuffer(m, np.uint8),
        count=int(np.prod(job.mask_shape))).reshape(job.mask_shape).astype(bool) for m in job.masks]
    if job.masks is None and job.settings.brush is not None:
        from phosphor.engine.trace_batch import tracked_masks
        masks = tracked_masks(job, scratch or tempfile.gettempdir(), progress=progress, cancel=cancel)
    model = bake_frames(gray, job.fps, job.settings, name=job.name,
                        masks=masks, progress=progress, cancel=cancel)
    from phosphor.engine.audio_clips import fingerprint
    trace = video_trace.make_trace(job.path, job.name, job.size_bytes,
        job.fingerprint or fingerprint(job.path), job.start, job.end, job.fps, job.settings, model)
    video_trace.write_bake(job.store, trace.model)
    return trace


def _cancel_check(cancel_path, parent_pid):
    last_check = None
    parent_gone = False
    def cancel():
        nonlocal last_check, parent_gone
        if os.path.exists(cancel_path):
            return True
        now = time.monotonic()
        if last_check is None or now - last_check >= .5:
            last_check = now
            if sys.platform == 'win32':
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                kernel.OpenProcess.restype = wintypes.HANDLE
                kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                kernel.WaitForSingleObject.restype = wintypes.DWORD
                kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = kernel.OpenProcess(0x00100000, False, parent_pid)  # SYNCHRONIZE
                if not handle:
                    parent_gone = True
                else:
                    try:
                        parent_gone = kernel.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0
                    finally:
                        kernel.CloseHandle(handle)
            else:
                parent_gone = os.getppid() != parent_pid
        return parent_gone
    return cancel


def worker_main(proto_in=None, proto_out=None):
    if proto_in is None:
        proto_in = os.fdopen(os.dup(0), 'rb')
        proto_out = os.fdopen(os.dup(1), 'wb')
        os.dup2(2, 1)
        sys.stdout = sys.stderr or os.fdopen(os.dup(2), 'w')
    try:
        if sys.platform == 'win32':
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        else:
            os.nice(5)
    except Exception:
        pass
    last = -1
    def progress(done, total):
        nonlocal last
        percent = int(done*100/max(1, total))
        if percent != last:
            last = percent
            _write(proto_out, ('progress', done, total))
    try:
        job, cancel_path, parent_pid = _read(proto_in)
        scratch = cancel_path + '.frames'
        trace = run_job(job, progress=progress, cancel=_cancel_check(cancel_path, parent_pid), scratch=scratch)
        _write(proto_out, ('done', trace))
    except Exception as error:
        _write(proto_out, ('error', str(error)))


def bake_in_process(job, progress=None, cancel=None):
    from phosphor.engine import video_trace
    root = str(Path(__file__).resolve().parents[2])
    command = ([sys.executable, '--trace-bake-worker'] if getattr(sys, 'frozen', False) else
        [sys.executable, '-c', 'import sys; sys.path.insert(0, '+repr(root)+
         '); from phosphor.engine.trace_bake import worker_main; worker_main()'])
    cancel_path = Path(tempfile.gettempdir()) / ('phosphor-trace-cancel-' + uuid.uuid4().hex)
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, creationflags=_NO_WINDOW | (0x4000 if sys.platform == 'win32' else 0))
    # Optional instance hook lets the window record evidence without a global mutable pid.
    if hasattr(progress, 'started'):
        progress.started(process.pid)
    messages = queue.Queue()
    errors = bytearray()
    errors_lock = threading.Lock()
    def drain():
        while True:
            data = process.stderr.read(4096)
            if not data: break
            with errors_lock:
                errors.extend(data)
                del errors[:-4096]
    def exchange():
        try:
            _write(process.stdin, (job, str(cancel_path), os.getpid()))
            process.stdin.close()
            while True:
                message = _read(process.stdout)
                messages.put(message)
                if message[0] in ('done', 'error'): break
        except Exception as error:
            messages.put(('eof', str(error)))
    drain_thread = threading.Thread(target=drain, daemon=True)
    reader = threading.Thread(target=exchange, daemon=True)
    drain_thread.start(); reader.start()
    try:
        while True:
            if cancel is not None and cancel():
                # Let decode_frames reap its FFmpeg before terminating the worker.
                cancel_path.touch()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
                raise ValueError('Trace cancelled.')
            try: message = messages.get(timeout=.05)
            except queue.Empty: continue
            if message[0] == 'progress':
                if progress is not None: progress(*message[1:])
            elif message[0] == 'done':
                trace = message[1]
                video_trace.remember_bake(trace.model)
                return trace
            else:
                if process.poll() is None: process.kill()
                process.wait()
                drain_thread.join()
                with errors_lock:
                    detail = errors.decode(errors='replace')[-400:]
                raise ValueError(message[1] if message[0] == 'error' else
                                 detail or message[1])
    finally:
        try:
            if process.poll() is None: process.kill()
            process.wait()
            reader.join(); drain_thread.join()
            for stream in (process.stdin, process.stdout, process.stderr):
                # Closing stdin flushes into a pipe the exited child no longer reads; on
                # Windows that raises EINVAL/EPIPE and would mask the real error above.
                try:
                    if not stream.closed: stream.close()
                except OSError: pass
        finally:
            cancel_path.unlink(missing_ok=True)
            shutil.rmtree(str(cancel_path) + '.frames', ignore_errors=True)
