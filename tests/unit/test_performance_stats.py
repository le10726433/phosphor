"""Performance HUD numbers (UI3): recent percentiles, swap pacing and row texts (Qt-free)."""
import unittest

import numpy as np

from phosphor.editor.performance_stats import RECENT, frame_stats, hud_rows, percentiles


class PercentileTests(unittest.TestCase):
    def test_only_the_last_240_samples_count(self):
        expected = np.percentile(range(1001-RECENT, 1001), (50, 95))
        p50, p95 = percentiles(range(1, 1001))
        self.assertEqual(RECENT, 240)
        self.assertAlmostEqual(p50, float(expected[0]))
        self.assertAlmostEqual(p95, float(expected[1]))
        self.assertGreater(p50, 800)  # The first 760 samples would pull it far down.

    def test_a_deque_tail_and_an_uneven_sample(self):
        from collections import deque
        values = deque((1.,) * 4000 + (1., 2., 3., 4., 50.) * 48, maxlen=4096)  # The last 240 are uneven.
        p50, p95 = percentiles(values)
        self.assertEqual((p50, p95), tuple(float(v) for v in np.percentile(list(values)[-240:], (50, 95))))
        self.assertLess(p50, p95)

    def test_empty_is_none(self):
        self.assertIsNone(percentiles([]))
        self.assertIsNone(percentiles((), recent=10))


class FrameStatsTests(unittest.TestCase):
    def test_144_hz_swaps(self):
        now = 2.
        swaps = [now-(99-index)/144 for index in range(100)]
        fps, interval = frame_stats(swaps, now)
        self.assertAlmostEqual(fps, 144., delta=.5)
        self.assertAlmostEqual(interval, 1000/144, delta=.1)

    def test_fewer_than_three_swaps_have_no_interval(self):
        self.assertEqual(frame_stats([], 1.), (0., None))
        self.assertEqual(frame_stats([.99], 1.), (0., None))
        fps, interval = frame_stats([.98, .99], 1.)
        self.assertAlmostEqual(fps, 100.)
        self.assertIsNone(interval)


class HudRowsTests(unittest.TestCase):
    def sample(self, **overrides):
        m = dict(synthesis_ms=[4.8], write_wait_ms=[], prep_ms=[], upload_ms=[], block_ms=10.,
                 swap_times=[.97, .98, .99, 1.], now=1., deferred_frames=12, underruns=0,
                 playing=True, backend='Direct3D 11')
        m.update(overrides)
        return dict(hud_rows(m))

    def test_labels_order_text_and_budget_share(self):
        rows = hud_rows(dict(synthesis_ms=[4.8], write_wait_ms=[], prep_ms=[], upload_ms=[], block_ms=10.,
                             swap_times=[.97, .98, .99, 1.], now=1., deferred_frames=12, underruns=0,
                             hidden_misses=3, playing=True, backend='Direct3D 11'))
        self.assertEqual([label for label, _ in rows],
                         ['Audio block', 'Audio write wait', 'Sample prep', 'GPU upload', 'Frames',
                          'Deferred frames', 'Underruns', 'Hidden-line misses', 'Backend'])
        values = dict(rows)
        self.assertEqual(values['Audio block'], '4.8 / 4.8 ms of 10.0 ms (48%)')
        self.assertEqual(values['Audio write wait'], '—')
        self.assertEqual(values['Sample prep'], '—')
        self.assertEqual(values['GPU upload'], '—')
        self.assertEqual(values['Frames'], '100 fps · p95 10.0 ms')
        self.assertEqual(values['Deferred frames'], '12')
        self.assertEqual(values['Underruns'], '0')
        self.assertEqual(values['Hidden-line misses'], '3')
        self.assertEqual(values['Backend'], 'Direct3D 11')

    def test_empty_rows_and_stopped_block(self):
        empty = dict(hud_rows(dict(synthesis_ms=[], write_wait_ms=[], prep_ms=[], upload_ms=[], block_ms=0.,
                                  swap_times=[], now=1., deferred_frames=0, underruns=0,
                                  playing=False, backend='')))
        self.assertEqual([empty[label] for label in ('Audio block', 'Audio write wait', 'Sample prep', 'GPU upload')],
                         ['—'] * 4)
        self.assertEqual(empty['Frames'], '0 fps')
        self.assertEqual(empty['Hidden-line misses'], '—')
        self.assertEqual(empty['Backend'], '—')
        self.assertEqual(self.sample(playing=False)['Audio block'], '—')
        self.assertEqual(self.sample(synthesis_ms=[])['Audio block'], '—')


class StoppedRowsTests(unittest.TestCase):
    def test_stopped_audio_rows_show_a_dash_but_display_rows_stay(self):
        m = dict(synthesis_ms=[1., 2., 9.], write_wait_ms=[3., 4.], prep_ms=[1., 5.], upload_ms=[.2, .4],
                 block_ms=10., swap_times=[], now=1., deferred_frames=2, underruns=1, playing=False, backend='D3D11')
        rows = dict(hud_rows(m))
        self.assertEqual((rows['Audio block'], rows['Audio write wait']), ('—', '—'))
        self.assertEqual(rows['Sample prep'], '3.0 / 4.8 ms')
        rows = dict(hud_rows(dict(m, playing=True, block_ms=2.7)))  # A Live MIDI block budget.
        p95 = float(np.percentile([1., 2., 9.], 95))
        self.assertEqual(rows['Audio block'], f'2.0 / {p95:.1f} ms of 2.7 ms ({round(p95 / 2.7 * 100)}%)')


if __name__ == '__main__':
    unittest.main()
