"""Check the hand-check audio thresholds with synthetic samples."""
import unittest

import numpy as np

from tests.smoke._handcheck import click_report, render_match


class HandcheckAudioTests(unittest.TestCase):
    def test_click_on_one_channel(self):
        rate = 48000
        action = rate // 2
        sine = .2 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
        samples = np.column_stack((sine, sine)).astype(np.float32)
        self.assertLessEqual(click_report(samples, rate, [action])[0]['ratio'], 1)
        samples[action:, 1] += .4
        result, = click_report(samples, rate, [action])
        self.assertGreater(result['ratio'], 1)
        self.assertEqual(result['frame'], action)

    def test_render_alignment_and_tolerance(self):
        samples = np.array([[.1, -.2], [.3, .4]], dtype=np.float32)
        delayed = np.vstack((np.zeros((4, 2), dtype=np.float32), samples))
        self.assertTrue(render_match(samples, delayed + np.vstack((np.zeros((4, 2)), np.full((2, 2), 5e-7)))))
        self.assertFalse(render_match(samples, samples + 2e-6))
        self.assertFalse(render_match(samples, samples[:1]))

class SkipReportTests(unittest.TestCase):
    """HF5: a hand check without a tool it needs reports SKIP with its reason, never PASS or FAIL."""
    def test_environment_skip_is_reported_and_not_a_failure(self):
        import contextlib, io
        from tests.smoke import _handcheck
        before = list(_handcheck.checks)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                with _handcheck.check('zz-01'):
                    raise _handcheck.EnvironmentSkip('ffmpeg is not installed on this machine')
            self.assertEqual(out.getvalue().strip(), 'HANDCHECK zz-01 SKIP ffmpeg is not installed on this machine')
            self.assertTrue(_handcheck.checks[-1][1])
        finally:
            _handcheck.checks[:] = before

    def test_run_smokes_reads_skip_lines(self):
        import importlib.util, pathlib
        path = pathlib.Path(__file__).resolve().parents[2] / 'tools' / 'run_smokes.py'
        spec = importlib.util.spec_from_file_location('run_smokes_under_test', path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        output = '\n'.join(('HANDCHECK a3-03 SKIP ffmpeg is not installed', 'HANDCHECK a3-04 PASS',
                            'HANDCHECK a3-05 SKIP'))
        self.assertEqual(module.skipped_checks(output),
                         ['a3-03: ffmpeg is not installed', 'a3-05: no reason given'])
