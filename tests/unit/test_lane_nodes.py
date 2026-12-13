"""Shared lane interaction rules run without Qt."""
import unittest
from phosphor.editor import lane_nodes as n
from phosphor.engine.automation import GAIN_RANGE


class LaneNodesTests(unittest.TestCase):
    def test_caps(self):
        self.assertEqual(n.CAPS['object'].value_range, GAIN_RANGE)
        self.assertTrue(n.CAPS['object'].cubic)
        self.assertEqual(n.CAPS['pan'].detents, (.5,))
        self.assertFalse(n.CAPS['switch'].continuous)
        self.assertTrue(n.CAPS['switch'].step_boolean)
        self.assertTrue(n.CAPS['velocity'].note_bound)
        for kind in ('clip-gain', 'phase', 'effect'):
            self.assertEqual(n.CAPS[kind], n.LaneCaps())

    def test_fine(self):
        self.assertEqual(n.drag_point((10, 20), (30, 8), shift=False, fine=True), ((15., 17.), None))
        self.assertEqual(n.drag_point((10, 20), (30, 8), shift=False, fine=False), ((30., 8.), None))

    def test_axis_lock(self):
        point, axis = n.drag_point((10, 20), (18, 24), shift=True, fine=False)
        self.assertEqual((point, axis), ((18., 20.), 'time'))
        self.assertEqual(n.drag_point((10, 20), (12, 60), shift=True, fine=False, axis=axis), ((12., 20.), 'time'))
        self.assertEqual(n.drag_point((10, 20), (12, 60), shift=False, fine=False, axis=axis), ((12., 60.), 'time'))
        self.assertEqual(n.drag_point((10, 20), (11, 10), shift=True, fine=False), ((10., 10.), 'value'))
        self.assertEqual(n.drag_point((0, 0), (9, 9), shift=True, fine=False)[1], 'time')
        self.assertEqual(n.drag_point((0, 0), (20, 2), shift=True, fine=False, axis='value'), ((0., 2.), 'value'))

    def test_slop(self):
        self.assertEqual(n.drag_point((0, 0), (3, 2), shift=True, fine=False, slop=3), ((3., 0.), 'time'))
        self.assertEqual(n.drag_point((0, 0), (2, 2), shift=True, fine=True), ((.5, .5), None))
        self.assertEqual(n.drag_point((0, 0), (10, 3), shift=True, fine=True), ((2.5, 0.), 'time'))
        self.assertEqual(n.drag_point((0, 0), (3, 20), shift=True, fine=True, axis='time'), ((.75, 0.), 'time'))
        self.assertEqual(n.drag_point((0, 0), (12, 4), shift=True, fine=True), ((3., 0.), 'time'))
        self.assertEqual(n.drag_point((0, 0), (16, 4), shift=True, fine=True), ((4., 0.), 'time'))
        self.assertEqual(n.drag_point((0, 0), (2, 0), shift=True, fine=False, slop=1)[1], 'time')

    def test_snap(self):
        self.assertEqual(n.snap_value(.54, (.5, .6), .05), .5)
        self.assertEqual(n.snap_value(.58, (.5, .6), .1), .6)
        self.assertEqual(n.snap_value(.7, (.5,), .05), .7)
        self.assertEqual(n.snap_value(.54, (.5,), 0), .54)
        self.assertEqual(n.snap_value(.54, (), .1), .54)

    def test_nudge(self):
        for shift in (False, True):
            for key, expected in {'left': (-1, shift, 0.), 'right': (1, shift, 0.),
                                  'up': (0, False, .1 if shift else .01),
                                  'down': (0, False, -.1 if shift else -.01)}.items():
                with self.subTest(key=key, shift=shift): self.assertEqual(n.nudge(key, shift), expected)
            self.assertIsNone(n.nudge('unknown', shift))

    def test_pick(self):
        picked = {1, 3}
        self.assertEqual(n.pick(picked, 2, False), {2})
        self.assertEqual(n.pick(picked, 1, False), picked)
        self.assertEqual(n.pick(picked, 2, True), {1, 2, 3})
        self.assertEqual(n.pick(picked, 1, True), picked)
        self.assertEqual(n.pick(set(), 2, False), {2})
        self.assertEqual(picked, {1, 3})


if __name__ == '__main__': unittest.main()
