"""Pure On/Off run movement."""
import unittest

from phosphor.engine import switch_lane as sw


class SwitchLaneTests(unittest.TestCase):
    def test_move_right_and_left(self):
        points = ((0., 1., 'hold'), (2., 0., 'hold'), (4., 1., 'hold'))
        self.assertEqual(sw.move_run(points, 2., 4., 1., 8.),
                         ((0., 1., 'hold'), (3., 0., 'hold'), (5., 1., 'hold')))
        self.assertEqual(sw.move_run(points, 2., 4., -1., 8.),
                         ((0., 1., 'hold'), (1., 0., 'hold'), (3., 1., 'hold')))

    def test_clamped(self):
        points = ((0., 1., 'hold'), (2., 0., 'hold'), (4., 1., 'hold'))
        self.assertEqual(sw.blocks(sw.move_run(points, 2., 4., -20., 8.), 8.),
                         ((0., 2., False), (2., 8., True)))
        self.assertEqual(sw.blocks(sw.move_run(points, 2., 4., 20., 8.), 8.),
                         ((0., 6., True), (6., 8., False)))

    def test_merge_and_whole_lane(self):
        points = ((0., 1., 'hold'), (2., 0., 'hold'), (4., 1., 'hold'), (6., 0., 'hold'))
        moved = sw.move_run(points, 2., 4., 3., 8.)
        sw.validate_switch(moved, 'Moved')
        self.assertEqual(sw.blocks(moved, 8.), ((0., 5., True), (5., 8., False)))
        for delta in (-10., 10.):
            self.assertEqual(sw.move_run(sw.DEFAULT, 0., 8., delta, 8.), sw.DEFAULT)

    def test_edge_runs_and_merged_pick(self):
        points = ((0., 0., 'hold'), (2., 1., 'hold'), (6., 0., 'hold'))
        self.assertEqual(sw.blocks(sw.move_run(points, 0., 2., 1., 8.), 8.),
                         ((0., 1., True), (1., 3., False), (3., 6., True), (6., 8., False)))
        self.assertEqual(sw.blocks(sw.move_run(points, 6., 8., -1., 8.), 8.),
                         ((0., 2., False), (2., 5., True), (5., 7., False), (7., 8., True)))
        self.assertEqual(sw.move_run(sw.DEFAULT, 2., 4., 1., 8.), sw.DEFAULT)


if __name__ == '__main__':
    unittest.main()
