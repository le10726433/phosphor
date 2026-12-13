"""Merged hidden-line fade weights and weighted route expansion."""
import unittest

import numpy as np

from phosphor.engine import occlusion as o


def rotate(p):
    ax, ay = np.deg2rad([25., 40.])
    rx = np.array([[1., 0., 0.], [0., np.cos(ax), -np.sin(ax)], [0., np.sin(ax), np.cos(ax)]])
    ry = np.array([[np.cos(ay), 0., np.sin(ay)], [0., 1., 0.], [-np.sin(ay), 0., np.cos(ay)]])
    return p @ rx.T @ ry.T


def cube():
    p = np.array([[x, y, z] for z in (-1., 1.) for y in (-1., 1.) for x in (-1., 1.)])
    quads = [[0, 1, 3, 2], [4, 5, 7, 6], [0, 1, 5, 4],
             [2, 3, 7, 6], [0, 2, 6, 4], [1, 3, 7, 5]]
    faces = np.array([[q[0], q[1], q[2]] for q in quads]+[[q[0], q[2], q[3]] for q in quads])
    edges = np.array([(a, b) for a in range(8) for b in range(a+1, 8)
                      if np.count_nonzero(p[a] != p[b]) == 1])
    p = rotate(p)
    return p, p.copy(), faces, edges


def spin(p, i, n=16):
    a = i*2*np.pi/n
    c, s = np.cos(a), np.sin(a)
    return p @ np.array([[c, 0., s], [0., 1., 0.], [-s, 0., c]]).T


def frame(spec, grid=256):
    keys = np.array([k for k, _, _ in spec], dtype=np.int64)
    cuts = [np.asarray(c, dtype=np.float64) for _, c, _ in spec]
    start = np.zeros(len(spec)+1, dtype=np.int64)
    start[1:] = np.cumsum([len(c) for c in cuts])
    fractions = np.concatenate(cuts) if cuts else np.empty(0, dtype=np.float64)
    hidden = (np.concatenate([np.asarray(h, dtype=bool) for _, _, h in spec])
              if spec else np.empty(0, dtype=bool))
    return o.Splits(keys, start, fractions, hidden, grid)


def empty():
    return o.Splits(np.empty(0, dtype=np.int64), np.array([0], dtype=np.int64),
                    np.empty(0, dtype=np.float64), np.empty(0, dtype=bool), 256)


def random_splits(rng):
    nk = int(rng.integers(0, 8))
    keys = np.sort(rng.choice(20, size=nk, replace=False)).astype(np.int64)
    cuts, hidden, start = [], [], [0]
    for _ in keys:
        n = int(rng.integers(0, 5))
        cut = np.sort(rng.choice(np.arange(1, 7), size=n, replace=False))/6.
        cuts.append(cut.astype(np.float64))
        hidden.extend(rng.integers(0, 2, n+1).astype(bool))
        start.append(start[-1]+n)
    return o.Splits(keys, np.array(start, dtype=np.int64),
                    np.concatenate(cuts) if cuts else np.empty(0, dtype=np.float64),
                    np.array(hidden, dtype=bool), 256)


def numpy_fade(frames):
    with o._condition:
        saved = o._merge_kernel
        o._merge_kernel = None
    try:
        return o.fade_splits(frames)
    finally:
        with o._condition:
            o._merge_kernel = saved


def edge_weights(w, key):
    q = int(np.searchsorted(w.keys, key))
    assert w.keys[q] == key
    return w.weights[w.start[q]+q:w.start[q+1]+q+1]


class FadeMergeTest(unittest.TestCase):
    def assert_same(self, a, b):
        for name in ('keys', 'start', 'fractions', 'hidden', 'weights'):
            self.assertTrue(np.array_equal(getattr(a, name), getattr(b, name)), name)

    def test_four_equal_frames_are_instant(self):
        p, occ, faces, edges = cube()
        q = spin(p, 13)
        s = o.visibility(q, q.copy(), faces, edges)
        self.assertGreater(len(s.fractions), 0)
        f = o.fade_splits([s, s, s, s])
        for name in ('keys', 'start', 'fractions', 'hidden'):
            self.assertTrue(np.array_equal(getattr(f, name), getattr(s, name)), name)
        self.assertTrue(np.array_equal(f.weights, (~s.hidden).astype(np.float64)))
        self.assertEqual(f.grid, s.grid)

    def test_weights_are_quarters(self):
        f, t = False, True
        frames = [
            frame([(5, [.25, .75], [f, t, t]), (7, [], [t]), (9, [], [f]),
                   (11, [.5], [t, t])]),
            frame([(5, [.25, .75], [f, f, f]), (7, [], [f]), (9, [], [f]),
                   (11, [.5], [t, f])]),
            frame([(5, [.25, .75], [f, f, t]), (7, [], [f]), (9, [], [f]),
                   (11, [.5], [f, t])]),
            frame([(5, [.25, .75], [f, f, f]), (7, [], [f]), (9, [], [f]),
                   (11, [.5], [t, f])]),
        ]
        w = o.fade_splits(frames)
        self.assertEqual(w.weights.dtype, np.float64)
        self.assertTrue(set(w.weights.tolist()) <= {0., .25, .5, .75, 1.})
        self.assertTrue(np.array_equal(w.keys, np.array([5, 7, 11], dtype=np.int64)))
        self.assertTrue(np.array_equal(edge_weights(w, 5), [1., .75, .5]))
        self.assertTrue(np.array_equal(edge_weights(w, 7), [.75]))
        self.assertTrue(np.array_equal(edge_weights(w, 11), [.25, .5]))

    def test_equal_cuts_once(self):
        f, t = False, True
        a = frame([(3, [.25, .5], [t, f, t])])
        b = frame([(3, [.5, .75], [f, t, f])])
        w = o.fade_splits([a, b])
        self.assertTrue(np.array_equal(w.fractions, [.25, .5, .75]))
        self.assertEqual(np.count_nonzero(w.fractions == .5), 1)
        self.assertTrue(np.array_equal(w.weights, [.5, 1., 0., .5]))

    def test_kernel_matches_numpy_random(self):
        if not o.ensure_compiled(60):
            self.skipTest('numba unavailable')
        rng = np.random.default_rng(20260714)
        for trial in range(60):
            m = 1+trial % 4
            frames = [random_splits(rng) for _ in range(m)]
            if trial % 4 == 0:
                frames[trial % m] = empty()
            self.assert_same(o.fade_splits(frames), numpy_fade(frames))

    def test_kernel_matches_numpy_cube(self):
        if not o.ensure_compiled(60):
            self.skipTest('numba unavailable')
        p, occ, faces, edges = cube()
        frames = []
        for i in range(16):
            q = spin(p, i)
            frames.append(o.visibility(q, q.copy(), faces, edges))
        for start in range(0, 16, 4):
            group = frames[start:start+4]
            self.assert_same(o.fade_splits(group), numpy_fade(group))

    def test_expand_weighted_matches_expand_route(self):
        keys = np.array([1, (1 << 32) | 2, (2 << 32) | 3], dtype=np.int64)
        start = np.array([0, 1, 2, 2], dtype=np.int64)
        fractions = np.array([.25, .5], dtype=np.float64)
        hidden = np.array([True, False, False, True, False], dtype=bool)
        splits = o.Splits(keys, start, fractions, hidden, 256)
        weighted = o.WeightedSplits(keys, start, fractions, hidden, 256, (~hidden).astype(np.float64))
        route = np.array([0, 1, 2, 3, 2, 1, 0], dtype=np.int64)
        expected_route, expected_hidden = o.expand_route(route, splits, 100)
        result, hidden_out, weights = o.expand_weighted(route, weighted, 100)
        self.assertTrue(np.array_equal(result, expected_route))
        self.assertTrue(np.array_equal(hidden_out, expected_hidden))
        self.assertTrue(np.array_equal(weights, (~expected_hidden).astype(np.float64)))

    def test_expand_weighted_directions(self):
        keys = np.array([1], dtype=np.int64)
        start = np.array([0, 1], dtype=np.int64)
        fractions = np.array([.5], dtype=np.float64)
        weights = np.array([.25, .75], dtype=np.float64)
        splits = o.WeightedSplits(keys, start, fractions, np.zeros(2, dtype=bool), 256, weights)
        result, hidden, w = o.expand_weighted(np.array([0, 1]), splits, 100)
        self.assertTrue(np.array_equal(result, [0, 100, 1]))
        self.assertTrue(np.array_equal(w, [.25, .75]))
        self.assertTrue(np.array_equal(hidden, w == 0))
        result, hidden, w = o.expand_weighted(np.array([1, 0]), splits, 100)
        self.assertTrue(np.array_equal(result, [1, 100, 0]))
        self.assertTrue(np.array_equal(w, [.75, .25]))
        result, hidden, w = o.expand_weighted(np.array([0, 1, 2]), splits, 100)
        self.assertTrue(np.array_equal(w, [.25, .75, 1.]))
        blank = o.WeightedSplits(np.empty(0, dtype=np.int64), np.array([0], dtype=np.int64),
                                 np.empty(0, dtype=np.float64), np.empty(0, dtype=bool),
                                 256, np.empty(0, dtype=np.float64))
        result, hidden, w = o.expand_weighted(np.array([0, 1]), blank, 100)
        self.assertTrue(np.array_equal(result, [0, 1]))
        self.assertTrue(np.array_equal(hidden, [False]))
        self.assertTrue(np.array_equal(w, [1.]))

    def test_one_signature(self):
        if not o.ensure_compiled(60):
            self.skipTest('numba unavailable')
        for name in ('_setup_kernel', '_raster_rows_kernel', '_classify_edges_kernel',
                     '_settle_kernel', '_merge_kernel'):
            self.assertEqual(len(getattr(o, name).signatures), 1, name)


if __name__ == '__main__':
    unittest.main()
