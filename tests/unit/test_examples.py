"""Bundled examples remain reproducible, self-contained and audible without Qt."""
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

import numpy as np

from phosphor.engine.composition import render_song
from phosphor.engine.signal_engine import Settings
from phosphor.storage.examples import EXAMPLES, EXAMPLES_DIR, examples
from phosphor.storage.project_files import project_document, read_project


class ExampleTests(unittest.TestCase):
    def test_listing_and_reading(self):
        expected = [(title, EXAMPLES_DIR/f'{slug}.project.json') for slug, title in EXAMPLES]
        self.assertEqual(len(expected), 4)
        self.assertEqual(examples(), expected)
        for title, path in examples():
            with self.subTest(title=title):
                notices = []
                project = read_project(path, notices)
                self.assertEqual(notices, [])
                self.assertGreaterEqual(len(project.clips), 1)
                self.assertFalse(project.audio_clips)
                self.assertLess(path.stat().st_size, 60_000)
                self.assertLessEqual(project.end_beats, 32.)

    def test_generated_documents(self):
        tools = Path(__file__).resolve().parents[2]/'tools'
        with patch.object(sys, 'path', [str(tools), *sys.path]):
            module = runpy.run_path(str(tools/'make_examples.py'))
        build, unversioned = module['build'], module['_unversioned']
        self.assertEqual(unversioned({'version': 1, 'nested': [{'version': 2, 'content': 3}]}),
                         {'nested': [{'content': 3}]})
        projects = build()
        self.assertEqual(tuple(projects), tuple(slug for slug, _ in EXAMPLES))
        for slug, project in projects.items():
            with self.subTest(slug=slug):
                shipped = json.loads((EXAMPLES_DIR/f'{slug}.project.json').read_text(encoding='utf-8'))
                self.assertEqual(unversioned(project_document(project)), unversioned(shipped))

    def test_render(self):
        times = np.arange(24_000, dtype=np.float64) / 48_000
        for title, path in examples():
            with self.subTest(title=title):
                samples = np.asarray(render_song(times, read_project(path, []), Settings()))
                self.assertTrue(np.isfinite(samples).all())
                self.assertGreater(np.max(np.abs(samples)), 1e-3)


if __name__ == '__main__':
    unittest.main()
