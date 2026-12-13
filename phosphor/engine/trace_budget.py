"""Video trace budgets and smoothing presets (VT4, planning/video-trace.md).

Presets and automatic detail resolve to the existing recipe's smoothing and points fields.
"""
from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path

from phosphor.audio.score_source import MIDI_FILE_SOURCE, SCALE_NAME, note_name
from phosphor.engine.frequency_drive import top_frequency
from phosphor.engine.trace_geometry import MIN_SLOT_POINTS, max_points

SMOOTHING_PRESETS = (('Off', 0.), ('Light', 1/30), ('Medium', 2/30), ('Strong', 4/30))
CUSTOM = 'Custom'
AUTO_FACTOR = 2.0
AUTO_MIN, AUTO_MAX = 128, 1500
FALLBACK_PITCH = 72


def smoothing_value(preset, fps) -> float:
    """Resolve a preset's Gaussian sigma in seconds to VT1's smoothing value."""
    for name, sigma in SMOOTHING_PRESETS:
        if name == preset:
            return 0. if sigma == 0 else round(min(1., sigma * fps / 4.), 6)
    raise ValueError(f'Unknown smoothing preset: {preset}.')


def smoothing_preset(smoothing, fps) -> str:
    """Find the first preset matching a recipe value, including percentage rounding."""
    for name, _ in SMOOTHING_PRESETS:
        if abs(smoothing_value(name, fps) - smoothing) <= 1e-4:
            return name
    return CUSTOM


def note_hz(pitch) -> float:
    """Convert a MIDI pitch, including fractional semitones, to frequency."""
    return 440 * 2 ** ((pitch - 69) / 12)


@dataclass(frozen=True)
class NoteRange:
    """The highest driving frequency and the explanation shown with its budget."""
    top_hz: float
    label: str
    assumed: bool


def _pitch_range(pitch) -> NoteRange:
    """Describe a known highest note."""
    hz = note_hz(pitch)
    return NoteRange(hz, f'highest note {note_name(pitch)} ({hz:.0f} Hz)', False)


def _fallback_range(source='no notes') -> NoteRange:
    """Describe the C5 assumption when a source has no known highest note."""
    hz = note_hz(FALLBACK_PITCH)
    return NoteRange(hz, f'{source}: assumes C5 ({hz:.0f} Hz)', True)


def composer_range(project, clip_index) -> NoteRange:
    """Use notes overlapping the clip, then the whole project, then assumed C5."""
    notes = project.notes
    if isinstance(clip_index, int) and 0 <= clip_index < len(project.clips):
        clip = project.clips[clip_index]
        if clip.settings.drive == 'frequency':
            from phosphor.engine.composition import clip_lane_clock
            offset = float(project.seconds(clip.start - clip.time_offset)) if clip.local_time else 0.
            hz = top_frequency(clip.settings.frequency, clip_lane_clock(clip, project)[1],
                               float(project.seconds(clip.start)) - offset, float(project.seconds(clip.end)) - offset)
            return NoteRange(hz, f'Frequency {hz:g} Hz', False)
        notes = tuple(note for note in notes if note.start < clip.end and note.end > clip.start) or notes
    return _pitch_range(max(note.pitch for note in notes)) if notes else _fallback_range()


@lru_cache(maxsize=32)
def _midi_range(path, mtime_ns, size) -> NoteRange:
    """Read a MIDI range once per file fingerprint without importing mido eagerly."""
    from phosphor.audio.score_source import midi_notes
    notes = midi_notes(path)
    return _pitch_range(max(note[2] for note in notes)) if notes else _fallback_range()


def sandbox_range(settings) -> NoteRange:
    """Resolve a Sandbox source's highest note, assuming C5 if it is unknown."""
    if settings.drive == 'frequency':
        hz = top_frequency(settings.frequency, settings.tempo, 0., 10.)
        return NoteRange(hz, f'Frequency {hz:g} Hz', False)
    if settings.source == SCALE_NAME:
        return _pitch_range(settings.scale_end)
    if settings.source == MIDI_FILE_SOURCE:
        try:
            if settings.midi_file:
                path = Path(settings.midi_file)
                stat = path.stat()
                return _midi_range(str(path), stat.st_mtime_ns, stat.st_size)
        except Exception:
            return _fallback_range()
        return _fallback_range()
    return _fallback_range('live MIDI')


def auto_points(sample_rate, top_hz, frames, strokes) -> int:
    """Budget twice the samples per note cycle within stroke and bake limits."""
    if (not math.isfinite(sample_rate) or sample_rate <= 0
            or not math.isfinite(top_hz) or top_hz <= 0
            or frames < 1 or strokes < 1):
        raise ValueError('Trace budgets need positive finite rates and at least one frame and stroke.')
    raw = round(AUTO_FACTOR * sample_rate / top_hz)
    low = max(AUTO_MIN, strokes * MIN_SLOT_POINTS)
    high = min(AUTO_MAX, max_points(frames))
    return min(high, max(low, raw))


def describe(sample_rate, note_range, points) -> str:
    """Explain a resolved budget using the playback rate and its driving note."""
    return f'{sample_rate/1000:g} kHz, {note_range.label}: {points:,} points'
