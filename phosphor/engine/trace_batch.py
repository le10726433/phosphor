"""Qt-free recipe preparation, child tracking and batch result landing."""
from dataclasses import dataclass, replace
from pathlib import Path

from phosphor.engine.trace_bake import BakeJob
from phosphor.engine.trace_geometry import TraceSettings, max_points
from phosphor.engine.video_decode import decode_frames, frame_total, working_size
from phosphor.engine.video_trace import VIDEO_TRACE_OBJECT


SMART_TRACKERS = ('sam2-half', 'sam2-full')


def smart_reason(tracker) -> str:
    from phosphor.engine import trace_ai
    if not trace_ai.runtime_available():
        return 'needs the AI pack (Smart track)'
    part = trace_ai.track_part(trace_ai.tracker_precision(tracker))
    if not trace_ai.installed((part,)):
        return 'Smart track models not downloaded (open it in the Video Tracer to get them)'
    return ''


def tracked_masks(job, folder, progress=None, cancel=None) -> list:
    tracker = job.settings.brush.tracker
    if tracker not in ('flow',) + SMART_TRACKERS:
        raise ValueError(f'This trace uses the {tracker} tracker, which batch rebake cannot run.')
    segmenter = None
    if tracker in SMART_TRACKERS:
        reason = smart_reason(tracker)
        if reason: raise ValueError(reason)
    from phosphor.engine.trace_session import FrameCache, TraceSession
    from phosphor.engine.trace_track import TrackCancelled
    count = frame_total(job.start, job.end, job.fps)
    width, height = job.size
    Path(folder).mkdir(parents=True, exist_ok=True)
    cache = FrameCache(count, width, height, folder=folder)
    try:
        if tracker in SMART_TRACKERS:
            from phosphor.engine import trace_ai
            part = trace_ai.track_part(trace_ai.tracker_precision(tracker))
            segmenter = trace_ai.Segmenter()
        decode_frames(job.ffmpeg, job.path, job.start, job.end, job.fps, job.size,
                      pix_fmt='rgb24', out=cache.data, sink=cache.mark_ready,
                      cancel=cancel, progress=progress)
        session = TraceSession(job.start, job.fps, count, width, height)
        session.load_keys((key.time, key.mask()) for key in job.settings.brush.keyframes)
        session.track(cache, cancel=cancel,
                      tracker=segmenter.tracker(part) if segmenter is not None else None,
                      pace=lambda: progress(session.tracked_count(), count) if progress else None)
        return session.all_masks()
    except TrackCancelled as error:
        raise ValueError('Trace cancelled.') from error
    finally:
        segmenter = None
        cache.close()


@dataclass(frozen=True)
class BatchItem:
    trace: object
    rows: tuple
    reason: str = ''


def _active(shape):
    return shape.solid == VIDEO_TRACE_OBJECT and shape.trace is not None


def batch_items(shapes, rows=()) -> tuple[BatchItem]:
    shapes = tuple(shapes)
    selected = {id(shapes[row].trace) for row in rows
                if 0 <= row < len(shapes) and _active(shapes[row])}
    traces, holders = {}, {}
    for row, shape in enumerate(shapes):
        if not _active(shape): continue
        key = id(shape.trace)
        if selected and key not in selected: continue
        traces[key] = shape.trace
        holders.setdefault(key, []).append(row)
    return tuple(BatchItem(trace, tuple(holders[key])) for key, trace in traces.items())


def skip_reason(trace, *, opencv=True, busy=(), fingerprint=None) -> str:
    try:
        if not trace.path or not Path(trace.path).is_file():
            return 'video not found'
        if trace.fingerprint:
            if fingerprint is None:
                from phosphor.engine.audio_clips import fingerprint
            if fingerprint(trace.path) != trace.fingerprint:
                return 'the video file changed'
    except OSError:
        return 'video not found'
    brush = trace.settings.brush
    if brush is not None and not opencv: return 'needs OpenCV'
    if any(trace is item for item in busy): return 'open in the Video Tracer'
    if brush is not None and brush.tracker in SMART_TRACKERS:
        return smart_reason(brush.tracker)
    if brush is not None and brush.tracker != 'flow':
        return f'uses the {brush.tracker} tracker'
    return ''


def batch_settings(trace, *, smoothing=None, detail=None, sample_rate=None, note_range=None) -> TraceSettings:
    values = {}
    count = frame_total(trace.start, trace.end, trace.fps)
    if smoothing is not None:
        from phosphor.engine.trace_budget import smoothing_value
        values['smoothing'] = smoothing_value(smoothing, trace.fps)
    if detail == 'auto':
        from phosphor.engine.trace_budget import auto_points
        values['points'] = auto_points(sample_rate, note_range.top_hz, count, trace.settings.max_strokes)
    elif detail is not None:
        values['points'] = detail
    settings = replace(trace.settings, **values)
    settings.validate()
    if settings.points > max_points(count):
        raise ValueError(f'At this length a trace holds at most {max_points(count):,} points per frame. '
                         'Lower the detail or shorten the trace.')
    return settings


def batch_job(trace, settings, ffmpeg, store, info) -> BakeJob:
    width, height = working_size(info, settings.work_size)
    path = Path(trace.path)
    return BakeJob(str(ffmpeg), trace.path, path.name, path.stat().st_size, trace.fingerprint,
                   trace.start, trace.end, trace.fps, (width, height), settings, None,
                   (height, width), str(store))


def land(shapes, results) -> tuple[tuple, int, tuple]:
    shapes = list(shapes)
    changed, missing = set(), []
    for original, new in results:
        rows = [i for i, shape in enumerate(shapes) if _active(shape) and shape.trace is original]
        if not rows:
            rows = [i for i, shape in enumerate(shapes) if _active(shape) and shape.trace == original]
        if not rows:
            missing.append(original)
        for row in rows:
            shapes[row] = replace(shapes[row], trace=new)
            changed.add(row)
    return tuple(shapes), len(changed), tuple(missing)
