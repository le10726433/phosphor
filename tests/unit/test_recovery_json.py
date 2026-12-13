"""HF4: paced recovery JSON preserves saved values without timing assertions."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.composition import COMPOSER, SANDBOX, Note, new_project, validate_project
from phosphor.engine.signal_engine import Settings
from phosphor.engine.transforms import Param
from phosphor.storage import app_files, autosave
from phosphor.storage.project_files import project_document, read_project, save_project


class Counter:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1


def large_project():
    return replace(new_project(), bpm=123.,
                   notes=tuple(Note(k * .25, .24, 60 + k % 8) for k in range(20000)))


class RecoveryJsonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_json_equivalence(self):
        small = [{}, [], 'é ✓', True, False, None, 42, -7, 1.25,
                 {'é ✓': [None, True, 3.5]}, {1: 'integer key'},
                 {'text': 1, 2: ['mixed keys']}, (1, 'é ✓', None)]
        big = [[{'index': k, 'nested': {'values': [k, None, 'é ✓']}} for k in range(1203)],
               [[k, k + 1, k + 2] for k in range(1001)],
               [list(range(700)) for _ in range(3)]]
        values = small + big + [list(range(length)) for length in (0, 1, 499, 500, 501)]
        for index, value in enumerate(values):
            with self.subTest(index=index):
                counter = Counter()
                self.assertEqual(json.loads(app_files.json_text(value, counter)),
                                 json.loads(json.dumps(value)))
                self.assertEqual(app_files.json_text(value),
                                 json.dumps(value, indent=2, allow_nan=False))
                if index >= len(small) and value:
                    self.assertGreater(counter.calls, 0)

    def test_every_encoder_call_is_bounded(self):
        """Gemini review: long strings and nested lists under the slice length are sliced too."""
        long_text = ('aé✓\U0001f600"\\\n' * 30000)
        values = [long_text, {'data': long_text}, [[list(range(70000))]],
                  [[list(range(400)) for _ in range(400)]], [long_text, 1]]
        calls = []
        real = app_files.json.dumps

        def dumps(value, *args, **kwargs):
            text = real(value, *args, **kwargs)
            calls.append(len(text))
            return text
        for value in values:
            with self.subTest(kind=type(value[0] if isinstance(value, list) else value).__name__):
                calls.clear()
                with patch.object(app_files.json, 'dumps', side_effect=dumps):
                    text = app_files.json_text(value, Counter())
                self.assertEqual(json.loads(text), json.loads(real(value)))
                self.assertLess(max(calls), 600_000)  # Never the whole value in one call.

    def test_pacer_stops_napping_when_told(self):
        stopped = [False]
        with patch.object(app_files.time, 'perf_counter', side_effect=(0., .002, .004, .006)), \
                patch.object(app_files.time, 'sleep') as sleep:
            pacer = app_files.Pacer(lambda: stopped[0])
            pacer()
            self.assertEqual(sleep.call_count, 1)
            stopped[0] = True
            pacer()
            self.assertEqual(sleep.call_count, 1)

    def test_write_now_is_not_paced(self):
        writer = autosave.RecoveryWriter(pid=987654321)
        self.addCleanup(writer.close, 5.)
        with patch.object(autosave, 'Pacer') as pacer:
            writer.write_now(self.root, COMPOSER, large_project())
            pacer.assert_not_called()
        path = autosave.recovery_path(self.root, writer.pid, COMPOSER)
        self.assertEqual(read_project(path).bpm, 123.)

    def test_nonfinite_rejected(self):
        for number in (float('nan'), float('inf'), -float('inf')):
            for value in (number, [number], {'nested': [number]}, {1: number}):
                for pause in (None, Counter()):
                    with self.subTest(value=value, paced=pause is not None):
                        with self.assertRaises(ValueError):
                            app_files.json_text(value, pause)

    def test_pacer_yields_and_resets_clock(self):
        with patch.object(app_files.time, 'perf_counter', side_effect=(0., .0005, .002, .003, .0035)), \
                patch.object(app_files.time, 'sleep') as sleep:
            pacer = app_files.Pacer()
            pacer()
            sleep.assert_not_called()
            pacer()
            sleep.assert_called_once_with(app_files.PACE_NAP)
            pacer()
            sleep.assert_called_once_with(app_files.PACE_NAP)

    def test_project_document_equivalence_and_order(self):
        project = new_project()
        first = project.clips[0]
        project = replace(project,
                          notes=tuple(Note(k * .25, .24, 60 + k % 8,
                                           glide=.1 if k % 3 == 0 else 0.) for k in range(1200)),
                          clips=(first, replace(first, start=16., name='Scene 2', color=2)),
                          markers=((4., 'é ✓'),), audio_tracks=(AudioTrack(),))
        counter = Counter()
        expected = project_document(project)
        paced = project_document(project, pause=counter)
        self.assertIsInstance(paced['notes'], app_files.JsonSlices)  # Encoded lazily, slice by slice.
        self.assertEqual(list(paced), list(expected))
        actual = json.loads(app_files.json_text(paced, counter))
        self.assertEqual(actual, json.loads(json.dumps(expected)))
        # Comparing text also checks key order in all nested dictionaries.
        self.assertEqual(json.dumps(actual), json.dumps(expected))
        self.assertGreaterEqual(counter.calls, 7)  # Validation and note slices, and each clip.

    def test_invalid_note_matches_unpaced_error(self):
        notes = [Note(k * .25, .24, 60) for k in range(1200)]
        notes[900] = replace(notes[900], length=-1.)
        project = replace(new_project(), notes=tuple(notes))
        with self.assertRaises(ValueError) as expected:
            validate_project(project)
        counter = Counter()
        with self.assertRaises(ValueError) as actual:
            validate_project(project, counter)
        self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertEqual(counter.calls, 1)

    def test_composer_recovery_round_trip(self):
        project = large_project()
        path = autosave.write_recovery(self.root, COMPOSER,
                                      autosave.document_writer(COMPOSER, project, app_files.Pacer()))
        self.assertEqual(project_document(read_project(path)), project_document(project))
        text = path.read_text(encoding='utf-8')
        self.assertEqual(text, json.dumps(json.loads(text), allow_nan=False, separators=(',', ':')) + '\n')
        # Explicit saves retain the original indented encoding.
        saved = self.root / 'saved.project.json'
        document = save_project(saved, project)
        self.assertEqual(saved.read_text(encoding='utf-8'),
                         json.dumps(document, indent=2, allow_nan=False) + '\n')
        for companion in (self.root / f'{autosave.os.getpid()}.lock', autosave.meta_path(path)):
            text = companion.read_text(encoding='utf-8')
            self.assertEqual(text, json.dumps(json.loads(text), indent=2, allow_nan=False) + '\n')

    def test_sandbox_recovery_round_trip(self):
        settings, mode, device = Settings(frequency=Param(220.)), 'drawing', 'test-device'
        path = autosave.write_recovery(self.root, SANDBOX,
                                      autosave.document_writer(SANDBOX, (settings, mode, device), app_files.Pacer()))
        self.assertEqual(app_files.read_scene(path), (settings, mode, device))

    def test_recovery_worker_round_trip(self):
        project = large_project()
        reports = []
        writer = autosave.RecoveryWriter(reports.append, pid=987654321)
        self.addCleanup(writer.close, 5.)
        with patch.object(autosave, 'Pacer', wraps=app_files.Pacer) as pacer:
            job = writer.submit(self.root, COMPOSER, project)
            self.assertIsNotNone(job)
            self.assertTrue(writer.flush(10.))
            self.assertIsNone(job.error)
            self.assertEqual(pacer.call_count, 1)
        self.assertEqual(reports, [])
        path = autosave.recovery_path(self.root, writer.pid, COMPOSER)
        self.assertEqual(project_document(read_project(path)), project_document(project))


if __name__ == '__main__':
    unittest.main()
