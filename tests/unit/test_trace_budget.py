"""VT4 trace smoothing presets and automatic point budgets (planning/video-trace.md)."""
from dataclasses import FrozenInstanceError
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from phosphor.audio.score_source import MIDI_FILE_SOURCE, SCALE_NAME
from phosphor.engine.composition import Clip, Note, Project
from phosphor.engine.signal_engine import Settings
from phosphor.engine.transforms import Param
from phosphor.engine.trace_budget import (
    AUTO_MAX, AUTO_MIN, CUSTOM, FALLBACK_PITCH, SMOOTHING_PRESETS, NoteRange,
    auto_points, composer_range, describe, note_hz, sandbox_range, smoothing_preset,
    smoothing_value,
)
from phosphor.engine.trace_geometry import MIN_SLOT_POINTS, max_points


class SmoothingTests(unittest.TestCase):
    def test_values_and_cap(self):
        for preset, fps, expected in (
                ('Strong', 30, 1.), ('Strong', 15, .5), ('Light', 24, .2),
                ('Off', 30, 0.), ('Medium', 30, .5),
                ('Strong', 30.01, 1.), ('Strong', 60, 1.), ('Strong', 240, 1.)):
            with self.subTest(preset=preset, fps=fps):
                self.assertEqual(smoothing_value(preset, fps), expected)

    def test_round_trip_including_percentage_rounding(self):
        for fps in (15, 24, 29.97, 30):
            for name, _ in SMOOTHING_PRESETS:
                value = smoothing_value(name, fps)
                for stored in (value, round(value * 100, 2) / 100):
                    with self.subTest(fps=fps, name=name, stored=stored):
                        self.assertEqual(smoothing_preset(stored, fps), name)

    def test_value_is_rounded_to_six_decimals(self):
        self.assertEqual(smoothing_value('Light', 29.971), .249758)

    def test_custom_and_unknown(self):
        self.assertEqual(smoothing_preset(.37, 30), CUSTOM)
        for name in ('Unknown', CUSTOM):
            with self.subTest(name=name), self.assertRaises(ValueError):
                smoothing_value(name, 30)

    def test_first_matching_preset_wins(self):
        self.assertEqual(smoothing_preset(1., 120), 'Light')


class PointBudgetTests(unittest.TestCase):
    def test_note_hz_including_fractional_pitch(self):
        self.assertEqual(note_hz(69), 440.)
        self.assertAlmostEqual(note_hz(69.5), 440 * 2 ** (1/24))

    def test_octave_budgets_at_48000(self):
        for pitch, expected in ((36, 1468), (48, 734), (60, 367), (72, 183)):
            with self.subTest(pitch=pitch):
                self.assertEqual(auto_points(48000, note_hz(pitch), 30, 8), expected)

    def test_rate_cap_and_high_note_floor(self):
        self.assertEqual(auto_points(192000, note_hz(36), 30, 8), AUTO_MAX)
        self.assertEqual(auto_points(48000, note_hz(108), 30, 8), AUTO_MIN)

    def test_stroke_floor(self):
        self.assertEqual(auto_points(48000, note_hz(108), 30, 32), 256)
        self.assertEqual(32 * MIN_SLOT_POINTS, 256)

    def test_frame_cap(self):
        for frames in (1801, 3000):
            with self.subTest(frames=frames):
                self.assertEqual(auto_points(192000, note_hz(36), frames, 8),
                                 min(AUTO_MAX, max_points(frames)))

    def test_frame_cap_wins_over_stroke_floor(self):
        self.assertEqual(auto_points(48000, note_hz(108), 20000, 32), max_points(20000))

    def test_invalid_inputs(self):
        for position in (0, 1):
            for value in (0, -1, math.nan, math.inf, -math.inf):
                args = [48000, note_hz(72), 30, 8]
                args[position] = value
                with self.subTest(position=position, value=value), self.assertRaises(ValueError):
                    auto_points(*args)
        for frames, strokes in ((0, 8), (-1, 8), (30, 0), (30, -1)):
            with self.subTest(frames=frames, strokes=strokes), self.assertRaises(ValueError):
                auto_points(48000, note_hz(72), frames, strokes)


class ComposerRangeTests(unittest.TestCase):
    def setUp(self):
        self.clip = Clip(4, 4, Settings())

    def test_overlapping_notes_win_and_boundaries_are_excluded(self):
        notes = (Note(0, 4, 96), Note(8, 1, 108), Note(3, 2, 60),
                 Note(5, 1, 67), Note(7, 2, 72))
        project = Project(notes=notes, clips=(self.clip,))
        result = composer_range(project, 0)
        self.assertAlmostEqual(result.top_hz, 523.2511306)
        self.assertEqual(result.label, 'highest note C5 (523 Hz)')
        self.assertFalse(result.assumed)

    def test_no_overlapping_notes_uses_project_maximum(self):
        project = Project(notes=(Note(0, 1, 60), Note(8, 1, 84)), clips=(self.clip,))
        result = composer_range(project, 0)
        self.assertAlmostEqual(result.top_hz, note_hz(84))
        self.assertEqual(result.label, 'highest note C6 (1047 Hz)')
        self.assertFalse(result.assumed)

    def test_empty_project_assumes_c5(self):
        result = composer_range(Project(clips=(self.clip,)), 0)
        self.assertEqual(result, NoteRange(note_hz(FALLBACK_PITCH),
                                          'no notes: assumes C5 (523 Hz)', True))

    def test_invalid_clip_index_uses_project_notes(self):
        project = Project(notes=(Note(0, 1, 84), Note(4, 1, 60)), clips=(self.clip,))
        for index in (-1, 1, 100, None):
            with self.subTest(index=index):
                self.assertEqual(composer_range(project, index).top_hz, note_hz(84))

    def test_no_clips_uses_project_notes(self):
        project = Project(notes=(Note(0, 1, 67),))
        self.assertEqual(composer_range(project, 0).label, 'highest note G4 (392 Hz)')

    def test_note_range_is_frozen(self):
        result = composer_range(Project(), 0)
        with self.assertRaises(FrozenInstanceError):
            result.assumed = False

    def test_description(self):
        result = composer_range(Project(notes=(Note(4, 1, 72),), clips=(self.clip,)), 0)
        self.assertEqual(describe(96000, result, 367),
                         '96 kHz, highest note C5 (523 Hz): 367 points')
        self.assertEqual(describe(44100, result, 1468),
                         '44.1 kHz, highest note C5 (523 Hz): 1,468 points')


class SandboxRangeTests(unittest.TestCase):
    def test_scale(self):
        result = sandbox_range(Settings(source=SCALE_NAME, scale_end=84))
        self.assertAlmostEqual(result.top_hz, 1046.5022612)
        self.assertEqual(result.label, 'highest note C6 (1047 Hz)')
        self.assertFalse(result.assumed)

    def test_single_tone(self):
        self.assertEqual(sandbox_range(Settings(drive='frequency', frequency=Param(110))),
                         NoteRange(110, 'Frequency 110 Hz', False))

    def test_midi_highest_pitch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'score.mid'
            path.touch()
            with patch('phosphor.audio.score_source.midi_notes',
                       return_value=[(0, 1, 60), (1, 2, 67)]) as read:
                result = sandbox_range(Settings(source=MIDI_FILE_SOURCE, midi_file=str(path)))
            read.assert_called_once_with(str(path))
        self.assertEqual(result, NoteRange(note_hz(67), 'highest note G4 (392 Hz)', False))

    def test_midi_cache_uses_path_modification_time_and_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'score.mid'
            path.write_bytes(b'a')
            settings = Settings(source=MIDI_FILE_SOURCE, midi_file=str(path))
            with patch('phosphor.audio.score_source.midi_notes',
                       side_effect=[[(0, 1, pitch)] for pitch in (60, 67, 72, 84)]) as read:
                self.assertEqual(sandbox_range(settings).top_hz, note_hz(60))
                self.assertEqual(sandbox_range(settings).top_hz, note_hz(60))
                read.assert_called_once()
                stat = path.stat()
                path.write_bytes(b'ab')
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.assertEqual(sandbox_range(settings).top_hz, note_hz(67))
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
                self.assertEqual(sandbox_range(settings).top_hz, note_hz(72))
                other = Path(directory) / 'other.mid'
                other.write_bytes(b'ab')
                os.utime(other, ns=(stat.st_atime_ns, path.stat().st_mtime_ns))
                self.assertEqual(sandbox_range(Settings(source=MIDI_FILE_SOURCE, midi_file=str(other))).top_hz,
                                 note_hz(84))
                self.assertEqual(read.call_count, 4)

    def test_midi_exceptions_assume_c5_and_allow_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.mid'
            path.touch()
            settings = Settings(source=MIDI_FILE_SOURCE, midi_file=str(path))
            for error in (ValueError, OSError, ImportError, RuntimeError):
                with self.subTest(error=error):
                    with patch('phosphor.audio.score_source.midi_notes', side_effect=error) as read:
                        result = sandbox_range(settings)
                    read.assert_called_once()
                    self.assertEqual(result, NoteRange(note_hz(72), 'no notes: assumes C5 (523 Hz)', True))

    def test_empty_midi_notes_assume_c5(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'empty.mid'
            path.touch()
            with patch('phosphor.audio.score_source.midi_notes', return_value=[]):
                result = sandbox_range(Settings(source=MIDI_FILE_SOURCE, midi_file=str(path)))
            self.assertTrue(result.assumed)
            self.assertEqual(result.top_hz, note_hz(72))

    def test_empty_or_missing_midi_path_assumes_c5(self):
        with tempfile.TemporaryDirectory() as directory:
            for path in ('', str(Path(directory) / 'missing.mid')):
                with self.subTest(path=path):
                    with patch('phosphor.audio.score_source.midi_notes') as read:
                        result = sandbox_range(Settings(source=MIDI_FILE_SOURCE, midi_file=path))
                    read.assert_not_called()
                    self.assertEqual(result, NoteRange(note_hz(72), 'no notes: assumes C5 (523 Hz)', True))

    def test_live_midi_assumes_c5(self):
        self.assertEqual(sandbox_range(Settings(source='Live MIDI')),
                         NoteRange(note_hz(72), 'live MIDI: assumes C5 (523 Hz)', True))


if __name__ == '__main__':
    unittest.main()
