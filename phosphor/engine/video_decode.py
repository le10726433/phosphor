"""Qt-free video probing and grayscale frame decoding through FFmpeg."""
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import threading
import tempfile
from dataclasses import dataclass

import numpy as np

MAX_TRACE_SECONDS = 60.
MAX_RATE = 30.
RATES = (15., 24., 30.)

_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_NO_VIDEO = 'The file has no video stream.'
_BAD_NUMBERS = 'Could not read the video length or frame rate.'
_FFPROBE_ENTRIES = ('stream=width,height,avg_frame_rate,r_frame_rate,duration'
                    ':format=duration')


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float


def ffprobe_beside(ffmpeg):
    """Return the ffprobe next to ffmpeg, else the one on PATH, else None."""
    if ffmpeg:
        path = pathlib.Path(str(ffmpeg))
        name = 'ffprobe.exe' if path.name.lower().endswith('.exe') else 'ffprobe'
        beside = path.with_name(name)
        if beside.is_file():
            return str(beside)
    return shutil.which('ffprobe')


def _positive_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(_BAD_NUMBERS)
    if number <= 0:
        raise ValueError(_BAD_NUMBERS)
    return number


def _fraction(value):
    try:
        text = str(value).strip()
        if '/' in text:
            numerator, denominator = text.split('/', 1)
            number = float(numerator) / float(denominator)
        else:
            number = float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        raise ValueError(_BAD_NUMBERS)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(_BAD_NUMBERS)
    return number


def _duration(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(_BAD_NUMBERS)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(_BAD_NUMBERS)
    return number


def parse_ffprobe(text):
    """Parse the JSON produced by the ffprobe command in probe()."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise ValueError(_BAD_NUMBERS)
    if not isinstance(data, dict):
        raise ValueError(_BAD_NUMBERS)
    streams = data.get('streams')
    if not streams:
        raise ValueError(_NO_VIDEO)
    stream = streams[0]
    if not isinstance(stream, dict):
        raise ValueError(_BAD_NUMBERS)
    width = _positive_int(stream.get('width'))
    height = _positive_int(stream.get('height'))
    rate = stream.get('avg_frame_rate')
    if rate in (None, '', '0/0'):
        rate = stream.get('r_frame_rate')
    fps = _fraction(rate)
    raw_duration = stream.get('duration')
    if raw_duration in (None, '', 'N/A'):
        fmt = data.get('format')
        raw_duration = fmt.get('duration') if isinstance(fmt, dict) else None
    duration = _duration(raw_duration)
    return VideoInfo(width, height, fps, duration)


def parse_ffmpeg_header(text):
    """Parse the stderr header printed by `ffmpeg -hide_banner -i FILE`."""
    text = str(text)
    video = re.search(r'Stream #.*?: Video:.*', text)
    if video is None:
        raise ValueError(_NO_VIDEO)
    match = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if match is None:
        raise ValueError(_BAD_NUMBERS)
    hours, minutes, seconds = match.groups()
    try:
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        raise ValueError(_BAD_NUMBERS)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(_BAD_NUMBERS)
    line = video.group(0)
    size = re.search(r'(\d{2,5})x(\d{2,5})', line)
    if size is None:
        raise ValueError(_BAD_NUMBERS)
    width, height = int(size.group(1)), int(size.group(2))
    rate = re.search(r'([\d.]+)\s+fps', line) or re.search(r'([\d.]+)\s+tbr', line)
    if rate is None:
        raise ValueError(_BAD_NUMBERS)
    try:
        fps = float(rate.group(1))
    except ValueError:
        raise ValueError(_BAD_NUMBERS)
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(_BAD_NUMBERS)
    return VideoInfo(width, height, fps, duration)


def probe(ffmpeg, path, runner=subprocess.run):
    """Read width, height, fps and duration, preferring ffprobe over ffmpeg."""
    name = pathlib.Path(str(path)).name
    ffprobe = ffprobe_beside(ffmpeg)
    try:
        if ffprobe:
            result = runner(
                [str(ffprobe), '-v', 'error', '-select_streams', 'v:0',
                 '-show_entries', _FFPROBE_ENTRIES, '-of', 'json', str(path)],
                capture_output=True, text=True, timeout=20,
                stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            if result.returncode != 0:
                error = (result.stderr or '').strip()
                if not error:
                    error = f'ffprobe exited with code {result.returncode}'
                raise ValueError(f'Could not read {name}: {error}')
            return parse_ffprobe(result.stdout)
        result = runner(
            [str(ffmpeg), '-hide_banner', '-i', str(path)],
            capture_output=True, text=True, timeout=20,
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        return parse_ffmpeg_header(result.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'Could not read {name}: {error}') from error


def trace_rate(fps, source_fps):
    """Choose the trace rate: an explicit RATES entry or the capped source."""
    if fps is None:
        try:
            source = float(source_fps)
        except (TypeError, ValueError):
            raise ValueError('Invalid source frame rate.')
        if not math.isfinite(source) or source <= 0:
            raise ValueError('Invalid source frame rate.')
        return min(source, MAX_RATE)
    try:
        rate = float(fps)
    except (TypeError, ValueError):
        raise ValueError('The frame rate must be 15, 24 or 30 fps.')
    if rate not in RATES:
        raise ValueError('The frame rate must be 15, 24 or 30 fps.')
    return rate


def frame_total(start, end, fps):
    """Number of frames from start through end, both ends included."""
    try:
        rate = float(fps)
        first = float(start)
        last = float(end)
    except (TypeError, ValueError):
        raise ValueError('Invalid trace timing.')
    if not (math.isfinite(rate) and math.isfinite(first) and math.isfinite(last)):
        raise ValueError('Invalid trace timing.')
    if rate <= 0:
        raise ValueError('Invalid trace timing.')
    span = last - first
    if first < 0 or span <= 0:
        raise ValueError('Invalid trace timing.')
    if span > MAX_TRACE_SECONDS + 1e-9:
        raise ValueError('A trace is at most 1 minute.')
    total = math.ceil(span * rate) + 1
    if total < 2:
        raise ValueError('Invalid trace timing.')
    return total


def _even(value):
    return max(2, int(round(value / 2.0)) * 2)


def working_size(info, long_side):
    """Even (width, height) with the longer side capped at long_side."""
    source_long = max(int(info.width), int(info.height))
    target = min(float(long_side), float(source_long))
    if target <= 0:
        raise ValueError('Invalid video size.')
    if info.width >= info.height:
        width = target
        height = target * info.height / info.width
    else:
        width = target * info.width / info.height
        height = target
    return _even(width), _even(height)


def decode_command(ffmpeg, path, start, count, fps, size, pix_fmt='gray'):
    """The exact FFmpeg argument list that streams grayscale raw frames."""
    width, height = size
    return [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-ss', f'{start:.6f}', '-i', str(path), '-frames:v', str(count),
            '-vf', f'fps={fps:.6g},scale={width}:{height}:flags=area',
            '-pix_fmt', pix_fmt, '-f', 'rawvideo', '-']


def _read_frame(stream, frame_bytes, width, height):
    data = bytearray()
    while len(data) < frame_bytes:
        chunk = stream.read(frame_bytes - len(data))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) < frame_bytes:
        return None
    shape = (height, width) if frame_bytes == height * width else (height, width, 3)
    return np.frombuffer(bytes(data), dtype=np.uint8).reshape(shape).copy()


def _stream_text(stream):
    if stream is None:
        return ''
    try:
        data = stream.read()
    except (OSError, ValueError):
        return ''
    if isinstance(data, bytes):
        return data.decode('utf-8', 'replace').strip()
    return str(data).strip()


def _kill(process):
    try:
        process.kill()
    except Exception:
        pass
    try:
        process.wait()
    except Exception:
        pass


def _close(process):
    for name in ('stdin', 'stdout', 'stderr'):
        pipe = getattr(process, name, None)
        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass


def decode_frames(ffmpeg, path, start, end, fps, size, progress=None, cancel=None,
                  popen=subprocess.Popen, pix_fmt='gray', out=None, sink=None):
    """Decode count grayscale uint8 frames as an array (count, height, width)."""
    count = frame_total(start, end, fps)
    width, height = size
    if pix_fmt not in ('gray', 'rgb24'):
        raise ValueError('Unsupported pixel format.')
    shape = (count, height, width) + ((3,) if pix_fmt == 'rgb24' else ())
    if out is not None and (out.shape != shape or out.dtype != np.uint8):
        raise ValueError('Invalid frame output array.')
    frame_bytes = width * height * (3 if pix_fmt == 'rgb24' else 1)
    process = None
    try:
        process = popen(
            decode_command(ffmpeg, path, start, count, fps, size, pix_fmt),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        # Drain stderr on its own thread: a file that makes FFmpeg print many warnings would
        # otherwise fill the pipe and block it while this thread waits for frames.
        errors = []
        stderr = getattr(process, 'stderr', None)
        drain = threading.Thread(target=lambda: errors.append(_stream_text(stderr)), name='video-decode-stderr', daemon=True)
        drain.start()
        frames = [] if out is None else out
        done = 0
        while done < count:
            if cancel is not None and cancel():
                raise ValueError('Trace cancelled.')
            frame = _read_frame(process.stdout, frame_bytes, width, height)
            if frame is None:
                break
            if out is None:
                frames.append(frame)
            else:
                out[done] = frame
            if sink is not None:
                sink(done)
            done += 1
            if progress is not None:
                progress(done, count)
        if not done:
            drain.join(5)
            error = (errors[0] if errors else '')[-400:]
            message = 'Could not decode the video.'
            if error:
                message += f' {error}'
            raise ValueError(message)
        while done < count:
            if out is None:
                frames.append(frames[-1].copy())
            else:
                out[done] = out[done - 1]
            if sink is not None:
                sink(done)
            done += 1
        return np.stack(frames, axis=0) if out is None else out
    except BaseException:
        if process is not None:
            _kill(process)
        raise
    finally:
        if process is not None:
            _close(process)
            try:
                process.wait()
            except Exception:
                pass


def decode_still(ffmpeg, path, time, size, cancel=None, popen=subprocess.Popen):
    """Read one colour frame, allowing cancellation of a blocked pipe."""
    width, height = size
    command = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin',
               '-ss', f'{time:.6f}', '-i', str(path), '-frames:v', '1',
               '-vf', f'scale={width}:{height}:flags=area',
               '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    process = popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    errors, frames, failures = [], [], []
    def read():
        try:
            frames.append(_read_frame(process.stdout, width * height * 3, width, height))
        except Exception as error:
            failures.append(error)
    drain = threading.Thread(target=lambda: errors.append(_stream_text(process.stderr)), daemon=True)
    reader = threading.Thread(target=read, daemon=True)
    drain.start()
    reader.start()
    try:
        while reader.is_alive():
            if cancel is not None and cancel():
                raise ValueError('Cancelled.')
            reader.join(.02)
        if cancel is not None and cancel():
            raise ValueError('Cancelled.')
        if failures or not frames or frames[0] is None:
            drain.join(5)
            raise ValueError('Could not decode the video. ' + (errors[0][-400:] if errors else ''))
        return frames[0]
    finally:
        _kill(process)
        reader.join(5)
        drain.join(5)
        _close(process)


def has_audio(ffmpeg, path, runner=subprocess.run):
    """Check audio streams without decoding the video."""
    probe_path = ffprobe_beside(ffmpeg)
    options = dict(capture_output=True, text=True, stdin=subprocess.DEVNULL,
                   creationflags=_NO_WINDOW, timeout=20)
    try:
        if probe_path:
            result = runner([str(probe_path), '-v', 'error', '-select_streams', 'a',
                             '-show_entries', 'stream=index', '-of', 'json', str(path)], **options)
            if result.returncode == 0:
                return bool(json.loads(result.stdout).get('streams'))
        result = runner([str(ffmpeg), '-hide_banner', '-i', str(path)], **options)
        return re.search(r'Stream #.*?: Audio:', result.stderr or '') is not None
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError(f'Could not read audio: {error}') from error


def extract_audio(ffmpeg, path, start, end, target, runner=subprocess.run):
    """Extract FLAC atomically beside its destination."""
    temporary = None
    try:
        target = pathlib.Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='phosphor-audio-', suffix='.flac', dir=target.parent)
        os.close(fd)
        result = runner([str(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error',
                         '-nostdin', '-ss', f'{start:.6f}', '-i', str(path),
                         '-t', f'{end-start:.6f}', '-vn', '-ac', '2', '-c:a', 'flac', temporary],
                        capture_output=True, text=True, stdin=subprocess.DEVNULL,
                        creationflags=_NO_WINDOW)
        if result.returncode:
            raise ValueError('Could not extract audio. ' + (result.stderr or '')[-400:].strip())
        os.replace(temporary, target)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'Could not extract audio: {error}') from error
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)
