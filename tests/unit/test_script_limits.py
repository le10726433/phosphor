"""Keep the shared stress fixture near both counted limits, without timing it."""
import unittest
from unittest.mock import patch

import numpy as np

from phosphor.engine import script_object as script
from tests.fixtures.script_limits import limits_script, calibration_scripts


class ScriptLimitsTests(unittest.TestCase):
    def test_counted_limits(self):
        code = limits_script()
        runners = []

        class CountingRunner(script._Runner):
            def __init__(self):
                super().__init__()
                runners.append(self)

        message = 'Retune tests/fixtures/script_limits.py for the current Script budgets.'
        with patch.object(script, '_Runner', CountingRunner):
            try:
                points = script.evaluate(code, np.arange(code.detail) / (code.detail - 1), .25, 120.)
            except script.ScriptError as exc:
                self.fail(f'{message} Evaluation failed: {exc}')
        self.assertEqual(len(runners), 1)
        runner = runners[0]
        for label, used, limit in (('ops', runner.ops, script.MAX_OPS),
                                   ('elements', runner.elements, script.MAX_ELEMENTS)):
            with self.subTest(budget=label):
                self.assertGreaterEqual(used / limit, .95, message)
                self.assertLessEqual(used / limit, 1., message)
        self.assertTrue(np.isfinite(points).all())
        self.assertLessEqual(float(np.abs(points).max()), 1.)
        self.assertGreater(float(np.ptp(points[:, :2], axis=0).min()), .5)

    def test_calibration_scripts(self):
        """Each bench calibration script uses 90-100 % of its budget and stays within the other."""
        for name, (code, budget) in calibration_scripts().items():
            runners = []

            class CountingRunner(script._Runner):
                def __init__(self):
                    super().__init__()
                    runners.append(self)

            with self.subTest(name=name), patch.object(script, '_Runner', CountingRunner):
                script.evaluate(code, np.arange(code.detail) / (code.detail - 1), 0., 120.)
                runner = runners[-1]
                used = runner.ops / script.MAX_OPS if budget == 'ops' else runner.elements / script.MAX_ELEMENTS
                self.assertGreaterEqual(used, .9)
                self.assertLessEqual(runner.ops, script.MAX_OPS)
                self.assertLessEqual(runner.elements, script.MAX_ELEMENTS)


if __name__ == '__main__':
    unittest.main()
