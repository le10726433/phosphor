"""Analytic occlusion, exact acceleration parity, and planner helpers."""
import hashlib
import os
import subprocess
import sys
import unittest
from unittest import mock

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


def torus():
    u, v = np.meshgrid(np.arange(16)*2*np.pi/16, np.arange(10)*2*np.pi/10, indexing='ij')
    p = np.column_stack(((1+.45*np.cos(v)).ravel()*np.cos(u).ravel(),
                         (1+.45*np.cos(v)).ravel()*np.sin(u).ravel(), .45*np.sin(v).ravel()))
    faces, edges = [], []
    for i in range(16):
        for j in range(10):
            a, b = i*10+j, ((i+1)%16)*10+j
            c, d = ((i+1)%16)*10+(j+1)%10, i*10+(j+1)%10
            faces.extend(((a, b, c), (a, c, d)))
            edges.extend((tuple(sorted((a, b))), tuple(sorted((a, d)))))
    p = rotate(p)
    return p, p.copy(), np.array(faces), np.array(sorted(set(edges)))


def soup(triangles=300, edge_count=200):
    rng = np.random.default_rng(873)
    v = rng.uniform(-1., 1., (triangles*3, 3))
    p = rng.uniform(-1.5, 1.5, (edge_count*2, 3))
    return p, v, np.arange(triangles*3).reshape(-1, 3), np.arange(edge_count*2).reshape(-1, 2)


def sliver(z=0.):
    # Leave pixel centres to nearer triangles that do not contain the edge.
    h = (6.+2*6e-6)/o.GRID
    v = np.array([[-2., -.09*h, z], [2., -.09*h, z], [0., .09*h, z],
                  [-3., .3*h, .5], [3., .3*h, .5], [0., 3., .5],
                  [-3., -.3*h, .5], [3., -.3*h, .5], [0., -3., .5]])
    return (np.array([[-.8, 0., -1.], [.8, 0., -1.]]), v,
            np.arange(9).reshape(-1, 3), np.array([[0, 1]]))


def far_sliver():
    # A crack between two nearer background triangles leaves the sample drawn with all four pixels nearer (a
    # suspect); a sliver 9 px away, in the next tile, reaches it only through the containment tolerance.
    span = 6.; pad = span*1e-6; h = (span+2*pad)/o.GRID; ox = -3.-pad
    x0 = ox+8*h*20+3*h
    v = np.array([[-3., .3*h, .5], [3., .3*h, .5], [0., 3., .5],
                  [-3., -.3*h, .5], [3., -.3*h, .5], [0., -3., .5],
                  [x0-h, 0., 1.], [x0+h, 0., 1.], [x0, 1e-7*h, 1.]])
    xs = x0-9*h
    return (np.array([[xs-.4*h, 0., -1.], [xs+.4*h, 0., -1.]]), v,
            np.arange(9).reshape(-1, 3), np.array([[0, 1]]))


def digest(s):
    h = hashlib.blake2b(digest_size=16)
    for a in s[:4]:
        h.update(a.tobytes())
    h.update(str(s.grid).encode('ascii'))
    return h.hexdigest()


def tiles_reference(v, faces, ox, oy, h, r):
    nt = r//o.TILE
    tiles = [[] for _ in range(nt*nt)]
    for t in range(len(faces)):
        xy = v[faces[t], :2]
        x0, y0 = xy[0]
        x1, y1 = xy[1]
        x2, y2 = xy[2]
        if abs((x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)) <= 1e-12*h*h:
            continue
        lo = np.clip(np.floor((xy.min(axis=0)-h-[ox, oy])/(o.TILE*h)), 0, nt-1).astype(np.int64)
        hi = np.clip(np.floor((xy.max(axis=0)+h-[ox, oy])/(o.TILE*h)), 0, nt-1).astype(np.int64)
        for j in range(lo[1], hi[1]+1):
            for i in range(lo[0], hi[0]+1):
                tiles[j*nt+i].append(t)
    return (np.r_[0, np.cumsum([len(t) for t in tiles], dtype=np.int64)],
            np.array([t for tile in tiles for t in tile], dtype=np.int64))


def parallel_cases():
    from tests.fixtures.dense_mesh import dense_mesh_obj
    from phosphor.engine.model_object import model_from_obj
    model = model_from_obj(dense_mesh_obj(50, 50))[0]
    dense = (rotate(model.vertices), rotate(model.occluder_points),
             model.occluder_faces, np.array(model.edges, dtype=np.int64))
    return (cube(), torus(), soup(), sliver(), dense)


def old_raster(v, keys, faces, ox, oy, h, r, planes, bounds, depth, owner, tile_count, tile_r):
    nt = tile_r//TILE
    for t in range(len(faces)):
        if not _triangle(v, keys, faces, t, ox, oy, h, r, planes, bounds):
            continue
        a, b, c = faces[t, 0], faces[t, 1], faces[t, 2]
        x0, y0, k0, gx, gy = planes[t]
        x1, y1 = v[b, 0], v[b, 1]
        x2, y2 = v[c, 0], v[c, 1]
        il = min(max(math.floor((min(x0, x1, x2)-h-ox)/(TILE*h)), 0), nt-1)
        ih = min(max(math.floor((max(x0, x1, x2)+h-ox)/(TILE*h)), 0), nt-1)
        jl = min(max(math.floor((min(y0, y1, y2)-h-oy)/(TILE*h)), 0), nt-1)
        jh = min(max(math.floor((max(y0, y1, y2)+h-oy)/(TILE*h)), 0), nt-1)
        for j in range(jl, jh+1):
            for i in range(il, ih+1):
                tile_count[j*nt+i] += 1
        area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
        s = 1. if area > 0 else -1.
        tol = 1e-9*abs(area)
        for j in range(bounds[t, 2], bounds[t, 3]+1):
            cy = oy+(j+.5)*h
            for i in range(bounds[t, 0], bounds[t, 1]+1):
                cx = ox+(i+.5)*h
                w0 = s*((x2-x1)*(cy-y1)-(y2-y1)*(cx-x1))
                w1 = s*((x0-x2)*(cy-y2)-(y0-y2)*(cx-x2))
                w2 = s*((x1-x0)*(cy-y0)-(y1-y0)*(cx-x0))
                if w0 >= -tol and w1 >= -tol and w2 >= -tol:
                    kc = k0+gx*(cx-x0)+gy*(cy-y0)
                    p = j*r+i
                    if kc > depth[p]:
                        depth[p], owner[p] = kc, t


class OcclusionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ready = o.ensure_compiled(60)

    def setUp(self):
        o.cache_clear()

    def equal(self, a, b):
        for aa, bb in zip(a[:4], b[:4]):
            self.assertEqual(aa.dtype, bb.dtype)
            self.assertEqual(aa.tobytes(), bb.tobytes())
            np.testing.assert_array_equal(aa, bb)
        self.assertEqual(a.grid, b.grid)

    def test_square(self):
        v = np.array([[-1., -1., 0.], [1., -1., 0.], [1., 1., 0.], [-1., 1., 0.]])
        faces, edges = np.array([[0, 1, 2], [0, 2, 3]]), np.array([[0, 1]])
        for z in (-.5, .5, 0.):
            p = np.array([[-2., 0., z], [2., 0., z]])
            s = o.visibility(p, v, faces, edges)
            if z < 0:
                np.testing.assert_allclose(s.fractions, [.25, .75], atol=(2.000004/o.GRID)/4, rtol=0)
                np.testing.assert_array_equal(s.hidden, [False, True, False])
                np.testing.assert_array_equal(s.start, [0, 2])
            else:
                self.assertEqual(len(s.keys), 0)
            self.equal(s, o._visibility_fallback(p, v, faces, edges))
            if self.ready:
                self.equal(s, o._visibility_kernel(p, v, faces, edges))

    def test_cube(self):
        for camera in (None, 4.):
            args = list(cube())
            if camera is not None:
                # Inputs are in the final frame: perspective projects xy too.
                for i in (0, 1):
                    args[i] = args[i].copy()
                    args[i][:, :2] *= (camera/(camera-args[i][:, 2]))[:, None]
            s = o.visibility(*args, camera=camera)
            expected = np.array([(0 << 32) | 1, (1 << 32) | 3, (1 << 32) | 5])
            np.testing.assert_array_equal(s.keys, expected)
            edges = args[3].astype(np.int64)
            edge_keys = (edges[:, 0] << 32) | edges[:, 1]
            self.assertEqual(np.count_nonzero(~np.isin(edge_keys, s.keys)), 9)
            self.assertEqual(len(s.fractions), 0)
            self.assertTrue(s.hidden.all())
            np.testing.assert_array_equal(s.start, [0, 0, 0, 0])
            self.equal(s, o._visibility_fallback(*args, camera=camera))
            if self.ready:
                self.equal(s, o._visibility_kernel(*args, camera=camera))

    def test_sample_containment(self):
        v = np.array([[-1., -1., 0.], [1., -1., 0.], [-1., 1., 0.]])
        edges = np.array([[0, 1]])
        # Probe either side of the diagonal within the same pixel neighbourhood.
        # Outside samples must not inherit an extrapolated neighbouring plane.
        for face in ([0, 1, 2], [2, 1, 0]):
            tol = o.CONTAIN_TOL*(2.000004/o.GRID)*(2.000004/o.GRID)
            for offset, hidden in ((-.0001, True), (.0001, False), (0., True),
                                   (.25*tol, True), (tol, False)):
                p = np.array([[.195, -.195+offset, -.5], [.205, -.205+offset, -.5]])
                args = p, v, np.array([face]), edges
                with self.subTest(face=face, offset=offset):
                    s = o._visibility_fallback(*args)
                    self.assertEqual(len(s.keys), int(hidden))
                    self.assertEqual(len(s.fractions), 0)
                    np.testing.assert_array_equal(s.hidden, [True] if hidden else [])
                    if self.ready:
                        self.equal(s, o._visibility_kernel(*args))

    def test_steep_float32_face(self):
        angle = np.deg2rad(89.)
        v = np.array([[-1., -1., -1.], [1., -1., 1.], [1., 1., 1.], [-1., 1., -1.]])
        v[:, 0] *= np.cos(angle)
        v[:, 2] *= np.sin(angle)
        p = np.array([v[0]*.8, v[2]*.8])
        args = p, v.astype(np.float32), np.array([[0, 1, 2], [0, 2, 3]]), np.array([[0, 1]])
        self.assertEqual(len(o.visibility(*args).keys), 0)
        if self.ready:
            self.equal(o._visibility_kernel(*args), o._visibility_fallback(*args))

    def test_comb(self):
        vertices, faces = [], []
        for i in range(10):
            x = -.9+i*.18
            b = len(vertices)
            vertices.extend(((x, -1., 0.), (x+.07, -1., 0.), (x+.07, 1., 0.), (x, 1., 0.)))
            faces.extend(((b, b+1, b+2), (b, b+2, b+3)))
        args = np.array([[-1., 0., -.5], [1., 0., -.5]]), np.array(vertices), np.array(faces), np.array([[0, 1]])
        s = o.visibility(*args)
        self.assertEqual(len(s.keys), 1)
        self.assertLessEqual(len(s.fractions), o.MAX_SPLITS)
        self.equal(s, o._visibility_fallback(*args))
        if self.ready:
            self.equal(s, o._visibility_kernel(*args))

    def runs(self, values):
        classes = np.array(values, dtype=bool)
        cuts, states, counts = np.zeros((1, o.MAX_SPLITS)), np.zeros((1, o.MAX_SPLITS+1), bool), np.full(1, -1)
        o._edge_runs(classes, 0, len(classes), cuts, states, counts, 0)
        return classes, cuts, states, counts

    def test_run_filter(self):
        c, _, _, n = self.runs([False, False, True, False, False])
        self.assertFalse(c.any())
        self.assertEqual(n[0], -1)
        c, _, _, n = self.runs([True, True, False, True, True])
        self.assertTrue(c.all())
        self.assertEqual(n[0], 0)
        # End runs are retained, and equal-length interior runs flip earliest.
        c, _, _, n = self.runs([False]*2+[True]*2+[False]*2+[True]*2+[False]*2+[True]*2+[False]*2)
        self.assertFalse(c[2])
        self.assertEqual(n[0], 4)
        c, _, _, n = self.runs([True, False, False])
        self.assertTrue(c[0])
        self.assertEqual(n[0], 1)

    def test_parallel_raster_and_classes_equal_one_thread(self):
        if not self.ready:
            self.skipTest(str(o.status()))
        kernel = o._kernel
        for case in parallel_cases():
            for camera in (None, 4.):
                expected = None
                reference = o._visibility_fallback(*case, camera=camera)
                for threads in (1, 3, 5, 8):
                    observed = []
                    def capture(*args):
                        # Each phase comparison starts with independent buffers.
                        probe = [a.copy() if isinstance(a, np.ndarray) else a for a in args]
                        kernel(*probe)
                        observed.append(tuple(probe[i].tobytes() for i in
                                              (13, 14, 11, 12, 16, 18))+
                                        (probe[19][:probe[20][0]].tobytes(),))
                        for i in (11, 12, 13, 14, 16, 18, 19, 20):
                            args[i][...] = probe[i]
                    with self.subTest(triangles=len(case[2]), camera=camera, threads=threads):
                        with mock.patch.object(o, 'THREADS', threads), \
                             mock.patch.object(o, '_kernel', side_effect=capture):
                            result = o._visibility_kernel(*case, camera=camera)
                        self.equal(result, reference)
                        if expected is None:
                            expected, splits = observed[0], result
                        self.assertEqual(observed[0], expected)
                        self.equal(result, splits)

    def test_one_thread_raster_equals_the_old_raster(self):
        if not self.ready:
            self.skipTest(str(o.status()))
        import numba
        import types
        ns = dict(vars(o))
        ns['_triangle'] = numba.njit(nogil=True)(
            types.FunctionType(o._triangle.__code__, ns, '_triangle'))
        raster = numba.njit(nogil=True)(
            types.FunctionType(old_raster.__code__, ns, 'old_raster'))
        kernel = o._kernel
        for case in parallel_cases():
            for camera in (None, 4.):
                def capture(*args):
                    probe = [a.copy() if isinstance(a, np.ndarray) else a for a in args]
                    v, vk, faces, p, pk, edges, ox, oy, h, r, span = probe[:11]
                    planes, bounds, depth, owner = probe[11:15]
                    tile_count, tile_r = probe[16:18]
                    raster(v, vk, faces, ox, oy, h, r, planes, bounds,
                           depth, owner, tile_count, tile_r)
                    valid = np.empty(len(faces), dtype=bool)
                    o._setup_kernel(args[0], args[1], args[2], ox, oy, h, r,
                                    args[11], args[12], args[16], tile_r, valid)
                    o._raster_rows_kernel(args[0], args[2], ox, oy, h, r,
                                          args[11], args[12], args[13], args[14], valid, 0, r)
                    for i in (11, 12, 13, 14, 16):
                        self.assertEqual(args[i].tobytes(), probe[i].tobytes())
                    # Reset phase outputs before the normal integration call.
                    for i, value in ((11, 0), (12, 0), (13, -np.inf), (14, -1), (16, 0)):
                        args[i].fill(value)
                    kernel(*args)
                with self.subTest(triangles=len(case[2]), camera=camera):
                    with mock.patch.object(o, '_kernel', side_effect=capture):
                        o._visibility_kernel(*case, camera=camera)

    def test_scratch_is_per_thread(self):
        if not self.ready:
            self.skipTest(str(o.status()))
        from concurrent.futures import ThreadPoolExecutor
        cases = (torus(), soup())
        expected = [o._visibility_kernel(*case) for case in cases]
        def repeat(i):
            for unused in range(4):
                self.equal(o._visibility_kernel(*cases[i]), expected[i])
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(repeat, i) for i in range(2)]
            for job in jobs:
                job.result()
        for i in range(2):
            self.equal(o._visibility_kernel(*cases[i]), expected[i])

    def test_kernel_parity(self):
        if not self.ready:
            self.skipTest(str(o.status()))
        for case in (cube(), torus(), soup(), sliver()):
            for camera in (None, 4.):
                with self.subTest(vertices=len(case[0]), camera=camera):
                    self.equal(o._visibility_kernel(*case, camera=camera),
                               o._visibility_fallback(*case, camera=camera))

    def phase_one(self, case, kernel):
        # Observe phase 1 before settlement to verify the missed-owner regression.
        run = o._kernel if kernel else o._numpy
        observed = []
        def capture(*args):
            run(*args)
            classes, suspects, found = args[-3:]
            observed.append((classes.copy(), suspects[:found[0]].copy()))
        with mock.patch.object(o, '_kernel' if kernel else '_numpy', side_effect=capture):
            result = o._visibility(*case, use_kernel=kernel)
        return result, observed[0]

    def test_hidden_behind_a_triangle_that_owns_no_pixel(self):
        for kernel in (False, True) if self.ready else (False,):
            s, (classes, suspects) = self.phase_one(sliver(), kernel)
            self.assertFalse(classes.any())
            self.assertGreater(len(suspects), 0)
            self.assertEqual(len(s.keys), 1)
            self.assertEqual(len(s.fractions), 0)
            np.testing.assert_array_equal(s.hidden, [True])
            self.equal(s, o._visibility_fallback(*sliver()))

    def test_suspects_never_hide_in_front(self):
        for kernel in (False, True) if self.ready else (False,):
            s, (classes, suspects) = self.phase_one(sliver(-2.), kernel)
            self.assertFalse(classes.any())
            self.assertGreater(len(suspects), 0)
            self.assertEqual(len(s.keys), 0)
            self.equal(s, o._visibility_fallback(*sliver(-2.)))

    def test_cube_has_no_effect(self):
        case = cube()
        for camera in (None, 4.):
            for kernel in (False, True) if self.ready else (False,):
                self.equal(o._visibility(*case, camera=camera, use_kernel=kernel),
                           o._visibility(*case, camera=camera, use_kernel=kernel, settle=False))

    def test_tile_index_is_conservative(self):
        for case in (cube(), torus(), soup(), sliver()):
            for camera in (None, 4.):
                for kernel in (False, True) if self.ready else (False,):
                    with self.subTest(vertices=len(case[0]), camera=camera, kernel=kernel):
                        self.equal(o._visibility(*case, camera=camera, use_kernel=kernel),
                                   o._visibility(*case, camera=camera, use_kernel=kernel, settle='all'))

    def test_slivers_reach_only_a_pixel_past_their_box(self):
        # Review (Gemini): for a sliver the containment tolerance alone reaches pixels past the triangle, so a full
        # scan hid a suspect 9 px away while the tile index (the sliver is in the next tile) did not. Phase 2 tests a
        # triangle only within a pixel of its box: both agree, and the far sample stays drawn.
        case = far_sliver()
        for kernel in (False, True) if self.ready else (False,):
            with self.subTest(kernel=kernel):
                tiled = o._visibility(*case, use_kernel=kernel)
                self.equal(tiled, o._visibility(*case, use_kernel=kernel, settle='all'))
                self.assertEqual(len(tiled.keys), 0)
                _, (classes, suspects) = self.phase_one(case, kernel)
                self.assertGreater(len(suspects), 0)

    def test_tiles_match_reference(self):
        whole_grid = np.array([[-4., -4., 0.], [8., -4., 0.], [-4., 8., 0.]])
        for v, faces in ((torus()[1:3]), (soup()[1:3]),
                         (whole_grid, np.array([[0, 1, 2], [0, 0, 1]])),
                         (whole_grid, np.empty((0, 3), dtype=np.int64)),
                         (whole_grid, np.array([[0, 0, 1]]))):
            for r in (o.GRID, o.DENSE_GRID):
                # The large triangle covers this entire grid; its degenerate neighbour is excluded.
                ox, oy, h = -1., -1., 2./r
                actual = o._tiles(v, faces, ox, oy, h, r)
                expected = tiles_reference(v, faces, ox, oy, h, r)
                for a, b in zip(actual, expected):
                    self.assertEqual(a.dtype, np.dtype(np.int64))
                    self.assertTrue(a.flags.c_contiguous)
                    self.assertTrue(a.flags.writeable)
                    self.assertEqual(a.tobytes(), b.tobytes())

    def test_kernel_tile_index_matches_numpy(self):
        if not self.ready:
            self.skipTest(str(o.status()))
        whole_grid = (np.array([[-.5, 0., -1.], [.5, 0., -1.]]),
                      np.array([[-4., -4., 0.], [8., -4., 0.], [-4., 8., 0.]]),
                      np.array([[0, 1, 2], [0, 0, 1]]), np.array([[0, 1]]))
        finish = o._settle_kernel
        observed = []

        def capture(*args):
            probe = [a.copy() if isinstance(a, np.ndarray) else a for a in args]
            # Exercise CSR construction even if phase 1 has no missed owners.
            if not probe[14][0]:
                probe[14][0], probe[13][0] = 1, 0
            finish(*probe)
            observed.append((probe[15].copy(), probe[16].copy()))

        for case in (torus(), soup(), sliver(), whole_grid):
            # Integration must never invoke the NumPy index on the kernel path.
            with mock.patch.object(o, '_tiles', side_effect=AssertionError('kernel called _tiles')):
                o._visibility_kernel(*case)
            for r in (o.GRID, o.DENSE_GRID):
                for tile_r in (r, o.TILE):
                    with self.subTest(vertices=len(case[1]), r=r, tile_r=tile_r):
                        p, v, faces, edges = case
                        p, v = (np.require(a, np.float64, ('C', 'W')) for a in (p, v))
                        faces, edges = (np.require(a, np.int64, ('C', 'W')) for a in (faces, edges))
                        ox, oy, h = -1., -1., 2./r
                        planes = np.zeros((len(faces), 5))
                        bounds = np.zeros((len(faces), 4), dtype=np.int64)
                        offsets = np.arange(len(edges)+1, dtype=np.int64)*2
                        classes = np.zeros(offsets[-1], dtype=bool)
                        suspects = np.empty(offsets[-1], dtype=np.int64)
                        found = np.zeros(1, dtype=np.int64)
                        tile_count = np.zeros((r//o.TILE)*(r//o.TILE), dtype=np.int64)
                        o._kernel(v, v[:, 2].copy(), faces, p, p[:, 2].copy(), edges,
                                  ox, oy, h, r, 4., planes, bounds, np.full(r*r, -np.inf),
                                  np.full(r*r, -1, dtype=np.int64), offsets, tile_count, tile_r,
                                  classes, suspects, found)
                        nt = tile_r//o.TILE
                        with mock.patch.object(o, '_settle_kernel', side_effect=capture):
                            o._settle_kernel(v, faces, p, p[:, 2].copy(), edges,
                                             ox, oy, h, tile_r, 4., planes, offsets,
                                             classes, suspects, found,
                                             np.zeros(nt*nt+1, dtype=np.int64),
                                             np.empty(tile_count.sum(), dtype=np.int64),
                                             np.zeros((len(edges), o.MAX_SPLITS)),
                                             np.zeros((len(edges), o.MAX_SPLITS+1), dtype=bool),
                                             np.full(len(edges), -1, dtype=np.int64),
                                             tile_count, np.empty(nt*nt, dtype=np.int64))
                        expected = o._tiles(v, faces, ox, oy, h, tile_r)
                        for actual, reference in zip(observed.pop(), expected):
                            self.assertEqual(actual.dtype, reference.dtype)
                            self.assertEqual(actual.tobytes(), reference.tobytes())

    def test_settled_samples_are_hidden_by_a_triangle(self):
        for case in (torus(), soup()):
            for camera in (None, 4.):
                for kernel in (False, True) if self.ready else (False,):
                    observed = []
                    run = o._kernel if kernel else o._numpy
                    finish = o._settle_kernel if kernel else o._settle_numpy
                    scalar_finish = o._settle if kernel else finish

                    def capture_phase_one(*args):
                        run(*args)
                        observed.append(args[-3].copy())

                    def capture_settled(*args):
                        # Hysteresis may hide short visible runs too. Observe settlement
                        # alone, then verify that the real finish matches it plus filtering.
                        probe = list(args)
                        for i in (12, 17, 18, 19):
                            probe[i] = args[i].copy()
                        with mock.patch.object(o, '_edge_runs'):
                            scalar_finish(*probe)
                        settled = probe[12].copy()
                        for e in range(len(probe[4])):
                            first, end = probe[11][e:e+2]
                            if probe[12][first:end].any():
                                o._edge_runs(probe[12], first, end-first, *probe[17:20], e)
                        finish(*args)
                        for i in (12, 17, 18, 19):
                            self.assertEqual(args[i].tobytes(), probe[i].tobytes())
                        observed.append((args, settled))

                    with mock.patch.object(o, '_kernel' if kernel else '_numpy', side_effect=capture_phase_one), \
                         mock.patch.object(o, '_settle_kernel' if kernel else '_settle_numpy', side_effect=capture_settled):
                        o._visibility(*case, camera=camera, use_kernel=kernel)
                    before, (args, after) = observed
                    v, faces, p, keys, edges, ox, oy, h, r, span, planes, offsets = args[:12]
                    changed = np.flatnonzero(after & ~before)
                    self.assertGreater(len(changed), 0)
                    for sample in changed:
                        e = np.searchsorted(offsets, sample, side='right')-1
                        n = offsets[e+1]-offsets[e]
                        f = (sample-offsets[e]+.5)/n
                        a, b = edges[e]
                        sx = p[a, 0]+f*(p[b, 0]-p[a, 0])
                        sy = p[a, 1]+f*(p[b, 1]-p[a, 1])
                        sk = keys[a]+f*(keys[b]-keys[a])
                        hidden = False
                        for t, face in enumerate(faces):
                            x0, y0 = v[face[0], :2]
                            x1, y1 = v[face[1], :2]
                            x2, y2 = v[face[2], :2]
                            area = (x1-x0)*(y2-y0)-(x2-x0)*(y1-y0)
                            if abs(area) <= 1e-12*h*h:
                                continue
                            s = 1. if area > 0 else -1.
                            tol = o.CONTAIN_TOL*h*h
                            w0 = s*((x2-x1)*(sy-y1)-(y2-y1)*(sx-x1))
                            w1 = s*((x0-x2)*(sy-y2)-(y0-y2)*(sx-x2))
                            w2 = s*((x1-x0)*(sy-y0)-(y1-y0)*(sx-x0))
                            _, _, k0, gx, gy = planes[t]
                            kf = k0+gx*(sx-x0)+gy*(sy-y0)
                            bias = o.BIAS_RELATIVE*span+o.SLOPE_BIAS*h*(abs(gx)+abs(gy))
                            if w0 >= -tol and w1 >= -tol and w2 >= -tol and kf > sk+bias:
                                hidden = True
                                break
                        self.assertTrue(hidden, (len(v), camera, kernel, sample))

    def test_disabled_subprocess(self):
        expected = digest(o.visibility(*torus()))
        code = ('from tests.unit.test_occlusion import torus,digest; '
                'from phosphor.engine import occlusion as o; '
                'assert not o.ENABLED; print(digest(o.visibility(*torus()))); '
                'assert o.fallback_calls()==1')
        env = dict(os.environ, PHOSPHOR_NUMBA='0')
        result = subprocess.run([sys.executable, '-c', code], cwd=os.getcwd(), env=env,
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), expected)

    def test_helpers(self):
        route = np.array([0, 1, 2, 1, 0])
        connectors = np.array([[2, 1]])
        np.testing.assert_array_equal(o.edges_to_test(route, connectors), [[0, 1]])
        np.testing.assert_array_equal(o.edges_to_test([0, 0, 1, 2], []), [[0, 1], [0, 2], [1, 2]])
        s = o._result([1], [0, 2], [.25, .75], [False, True, True], o.GRID)
        np.testing.assert_array_equal(o.split_values(np.array([0., 8., 16.]), s), [2., 6.])
        np.testing.assert_array_equal(o.split_values(np.array([[0., 2.], [8., 10.], [16., 18.]]), s),
                                      [[2., 4.], [6., 8.]])
        new, hidden = o.expand_route(route, s, 3)
        np.testing.assert_array_equal(new, [0, 3, 4, 1, 2, 1, 4, 3, 0])
        np.testing.assert_array_equal(hidden, [False, True, True, False, False, True, True, False])
        all_hidden = o._result([1], [0, 0], [], [True], o.GRID)
        new, hidden = o.expand_route(route, all_hidden, 3)
        np.testing.assert_array_equal(new, route)
        np.testing.assert_array_equal(hidden, [True, False, False, True])
        empty = o._result([], [0], [], [], o.GRID)
        new, hidden = o.expand_route(route, empty, 3)
        np.testing.assert_array_equal(new, route)
        self.assertFalse(hidden.any())
        self.assertEqual(o.split_values(np.zeros((3, 2)), empty).shape, (0, 2))

    def test_digest_covers_the_same_bytes(self):
        rng = np.random.default_rng(31)
        dtypes = (np.float64, np.float64, np.int64, np.int64)
        random = (rng.normal(size=(13, 3)), rng.normal(size=(9, 3)),
                  rng.integers(0, 9, size=(7, 3)), rng.integers(0, 13, size=(11, 2)))
        empty = tuple(np.empty((0, n), dtype=d) for n, d in zip((3, 3, 3, 2), dtypes))
        for inputs in (cube(), random, empty):
            arrays = [np.require(a, d, ('C', 'W')) for a, d in zip(inputs, dtypes)]
            for camera in (None, 4.0):
                for r in (o.GRID, o.DENSE_GRID):
                    digest = hashlib.blake2b(digest_size=16)
                    for a in arrays:
                        digest.update(np.asarray(a.shape, dtype=np.int64).tobytes())
                        digest.update(a.tobytes())
                    digest.update(repr((None if camera is None else float(camera), r)).encode('ascii'))
                    self.assertEqual(o._digest(arrays, camera, r), digest.digest())

    def test_edges_memo(self):
        o.cache_clear()
        route = np.array([0, 1, 2, 1, 0])
        connectors = np.array([[2, 1]])
        route.setflags(write=False); connectors.setflags(write=False)
        result = o.edges_to_test(route, connectors)
        np.testing.assert_array_equal(result, o._edges_to_test(route, connectors))
        self.assertEqual(result.dtype, np.dtype(np.int64))
        self.assertEqual(result.shape, (1, 2))
        self.assertFalse(result.flags.writeable)
        self.assertIs(result, o.edges_to_test(route, connectors))
        other = np.array([0, 3, 4]); other.setflags(write=False)
        different = o.edges_to_test(other, connectors)
        np.testing.assert_array_equal(different, o._edges_to_test(other, connectors))
        self.assertIsNot(result, different)
        self.assertIs(different, o.edges_to_test(other, connectors))
        for r, c in ((route.copy(), connectors.copy()), (route.copy(), connectors),
                     (route, connectors.copy()), (route.tolist(), connectors.tolist())):
            a, b = o.edges_to_test(r, c), o.edges_to_test(r, c)
            np.testing.assert_array_equal(a, o._edges_to_test(r, c))
            np.testing.assert_array_equal(a, b)
            self.assertIsNot(a, b)
            self.assertTrue(a.flags.writeable)
            self.assertTrue(b.flags.writeable)
        for i in range(o.EDGES_MEMO_ENTRIES+3):
            r = np.array([0, i+5]); r.setflags(write=False)
            o.edges_to_test(r, connectors)
        with o._edges_memo_lock:
            self.assertLessEqual(len(o._edges_memo), o.EDGES_MEMO_ENTRIES)
        o.cache_clear()
        with o._edges_memo_lock:
            self.assertEqual(len(o._edges_memo), 0)

    def test_visibility_requires_once(self):
        o.cache_clear()
        with mock.patch.object(o.np, 'require', wraps=np.require) as require:
            o.visibility(*cube())
        self.assertEqual(require.call_count, 4)  # Depth keys now use writable scratch.

    def test_empty_and_depth(self):
        p, v, f, e = cube()
        for args in ((p, v, f[:0], e), (p, v, f, e[:0]), (p, v*0, f, e)):
            s = o.visibility(*args)
            self.assertEqual(len(s.keys), 0)
            np.testing.assert_array_equal(s.start, [0])
        np.testing.assert_array_equal(o.depth_keys([1, 2]), [1., 2.])
        np.testing.assert_array_equal(o.depth_keys([0., 4., 5.], 4.), [.25, 5., 5.])
        with self.assertRaises(ValueError):
            o.depth_keys([0.], 0.)

    def test_cache(self):
        args = cube()
        s = o.visibility(*args)
        self.assertIs(s, o.visibility(*(a.copy() for a in args)))
        self.assertEqual(o.cache_info()['hits'], 1)
        for a in s[:4]:
            self.assertFalse(a.flags.writeable)
            if a.size:
                with self.assertRaises(ValueError):
                    a.flat[0] = 0
        p, v, f, e = args
        for i in range(o.VISIBILITY_CACHE_ENTRIES+3):
            o.visibility(p+i*.001, v, f[:0], e)
        self.assertLessEqual(o.cache_info()['entries'], o.VISIBILITY_CACHE_ENTRIES)
        self.assertLessEqual(o.cache_info()['bytes'], o.VISIBILITY_CACHE_BYTES)
        o.cache_clear()
        with mock.patch.object(o, 'VISIBILITY_CACHE_BYTES', 1):
            o.visibility(*args)
            self.assertEqual(o.cache_info()['entries'], 0)

    def test_kernel_not_ready_raises_as_before(self):
        p, v, f, e = cube()
        with mock.patch.object(o, '_kernel', None), mock.patch.object(o, '_prepare_kernel', None), \
                mock.patch.object(o, '_gather_kernel', None):
            with self.assertRaisesRegex(RuntimeError, 'not ready'):
                o._visibility_kernel(p, v, f, e)
            s = o._visibility_kernel(p, v*0, f, e)  # Zero span: the empty result, as before.
            self.assertEqual(len(s.keys), 0)
            with self.assertRaises(ValueError):
                o._visibility_kernel(p, v, f, e, camera=0.)

    def test_fallback_counter(self):
        before = o.fallback_calls()
        with mock.patch.object(o, '_kernel', None), mock.patch.object(o, 'warm_up'):
            a = o.visibility(*cube())
            self.assertIs(a, o.visibility(*cube()))
        self.assertEqual(o.fallback_calls(), before+1)
        if self.ready:
            o.cache_clear()
            o.visibility(*cube())
            self.assertEqual(o.fallback_calls(), before+1)


class PrepareGatherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not o.ensure_compiled(): raise unittest.SkipTest(str(o.status()))

    def equal_arrays(self, a, b):
        np.testing.assert_array_equal(a, b)
        if a.dtype == np.float64:
            np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))

    def test_prepare_and_gather_equal_their_twins(self):
        rng = np.random.default_rng(1907)
        cases = [cube(), torus()]
        for i in range(200):
            p, v = rng.normal(size=(20, 3)), rng.normal(size=(12, 3))
            p[1] = p[0]  # Zero length and capped length, respectively.
            p[3, 0] = 1e15
            edges = np.array([(a, b) for a in range(20) for b in range(a+1, 20)
                              if (a, b) not in ((0, 1), (2, 3))], dtype=np.int64)
            rng.shuffle(edges)
            edges = edges[:16].copy()
            edges[:2] = [[0, 1], [2, 3]]
            edges[::2] = edges[::2, ::-1]
            cases.append((p, v, np.arange(12, dtype=np.int64).reshape(-1, 3), edges))
        p, v, faces, edges = cube()
        cases.extend(((p, v*0., faces, edges), (p[:0], v[:0], faces[:0], edges[:0])))
        for value in (np.nan, np.inf, -np.inf):
            for which, column in ((0, 2), (1, 2), (1, 0), (1, 1)):
                args = [a.copy() for a in (p, v, faces, edges)]
                args[which][0, column] = value
                cases.append(tuple(args))
        for case, (p, v, faces, edges) in enumerate(cases):
            edges = np.require(edges, np.int64, ('C', 'W'))
            r = o.GRID if case % 2 else o.DENSE_GRID
            e, k = len(edges), len(faces)
            buffers = [np.full(len(p), 7.), np.full(len(v), 7.), np.full(e+1, 7, dtype=np.int64),
                       np.full((k, 5), 7.), np.full((k, 4), 7, dtype=np.int64),
                       np.full(r*r, 7.), np.full(r*r, 7, dtype=np.int64),
                       np.full((e, o.MAX_SPLITS), 7.), np.ones((e, o.MAX_SPLITS+1), dtype=bool),
                       np.full(e, 7, dtype=np.int64), np.full(1, 7, dtype=np.int64),
                       np.full((r//o.TILE)*(r//o.TILE), 7, dtype=np.int64), np.full(5, 7.)]
            twin = [a.copy() for a in buffers]
            camera = 4. if case % 3 else 0.
            args = p, v, edges, camera, bool(camera), r
            with np.errstate(all='ignore'):
                o._prepare_kernel(*args, *buffers)
                o._prepare_numpy(*args, *twin)
            for a, b in zip(buffers, twin): self.equal_arrays(a, b)
            if case < 202: self.assertEqual(buffers[-1][4], 1.)
            if case in (202, 203): self.assertEqual(buffers[-1][4], 0.)
            if 2 <= case < 202:
                self.assertEqual(buffers[2][1], o.MIN_SAMPLES)
                self.assertEqual(buffers[2][2]-buffers[2][1], o.MAX_SAMPLES_FACTOR*r)
            counts = rng.integers(-1, o.MAX_SPLITS+1, e, dtype=np.int64)
            cuts = rng.random((e, o.MAX_SPLITS))
            states = rng.integers(0, 2, (e, o.MAX_SPLITS+1)).astype(bool)
            output = [np.full(e, -9, dtype=np.int64), np.full(e+1, -9, dtype=np.int64),
                      np.full(e*o.MAX_SPLITS, -9.), np.zeros(e*(o.MAX_SPLITS+1), dtype=bool),
                      np.full(e, -9, dtype=np.int64), np.full(3, -9, dtype=np.int64)]
            keys = (edges[:, 0] << 32) | edges[:, 1]
            kept = keys[counts >= 0]
            if len(kept) > 1 and (np.diff(kept) <= 0).any():
                # Unsorted or repeated kept keys are left to the NumPy twin (_visibility_arrays calls it on sizes[0] == -1).
                o._gather_kernel(edges, counts, cuts, states, *output)
                self.assertEqual(output[-1][0], -1)
                order = np.argsort(keys)
                edges, counts, cuts, states = (np.ascontiguousarray(a[order]) for a in (edges, counts, cuts, states))
                output = [np.full(e, -9, dtype=np.int64), np.full(e+1, -9, dtype=np.int64),
                          np.full(e*o.MAX_SPLITS, -9.), np.zeros(e*(o.MAX_SPLITS+1), dtype=bool),
                          np.full(e, -9, dtype=np.int64), np.full(3, -9, dtype=np.int64)]
            twin = [a.copy() for a in output]
            o._gather_kernel(edges, counts, cuts, states, *output)
            o._gather_numpy(edges, counts, cuts, states, *twin)
            self.assertGreaterEqual(output[-1][0], 0)
            for a, b in zip(output, twin): self.equal_arrays(a, b)

    def test_twins_on_fixtures(self):
        from unittest.mock import patch
        from phosphor.engine import signal_engine as se
        from phosphor.engine.signal_engine import Shape
        from phosphor.engine.model_object import MODEL_OBJECT
        from tests.fixtures.dense_mesh import animated_dense_model
        from tests.unit.golden_scenes import scene, spin

        if not o.ensure_compiled(60): self.skipTest('Numba kernel unavailable')
        model = animated_dense_model()
        fixtures = [(f'dense_{change}', (Shape(solid=MODEL_OBJECT, model=model,
                     hidden_lines=True, hidden_change=change, transforms=(spin(),)),), 60)
                    for change in ('Instant', 'Fade')]
        fixtures.append(('hidden_concave', scene('hidden_concave').shapes, 10))
        visibility, gather = o.visibility, o._gather_kernel
        for name, shapes, frames in fixtures:
            se.scene_plan.cache_clear()
            o.cache_clear()
            calls = []

            def record(points, occluder, faces, edges, camera=None, owner=None):
                calls.append((tuple(a.copy() for a in (points, occluder, faces, edges)), camera))
                return visibility(points, occluder, faces, edges, camera=camera, owner=owner)

            with patch.object(o, 'visibility', side_effect=record):
                for frame in range(frames):
                    se.scene_plan(frame, 60., shapes, 'No changes', 8.)
            self.assertTrue(calls, name)
            for index, (arrays, camera) in enumerate(calls):
                with self.subTest(fixture=name, call=index):
                    p, v, faces, edges = (np.require(a, d, ('C', 'W')) for a, d in
                                         zip(arrays, (np.float64, np.float64, np.int64, np.int64)))
                    r = o.GRID if len(faces) <= o.DENSE_TRIANGLES else o.DENSE_GRID
                    e, k = len(edges), len(faces)
                    buffers = [np.full(len(p), 7.), np.full(len(v), 7.), np.full(e+1, 7, dtype=np.int64),
                               np.full((k, 5), 7.), np.full((k, 4), 7, dtype=np.int64),
                               np.full(r*r, 7.), np.full(r*r, 7, dtype=np.int64),
                               np.full((e, o.MAX_SPLITS), 7.), np.ones((e, o.MAX_SPLITS+1), dtype=bool),
                               np.full(e, 7, dtype=np.int64), np.full(1, 7, dtype=np.int64),
                               np.full((r//o.TILE)*(r//o.TILE), 7, dtype=np.int64), np.full(5, 7.)]
                    twin = [a.copy() for a in buffers]
                    args = p, v, edges, float(camera) if camera is not None else 0., camera is not None, r
                    o._prepare_kernel(*args, *buffers)
                    o._prepare_numpy(*args, *twin)
                    for a, b in zip(buffers, twin): self.equal_arrays(a, b)

                    result = o._visibility_kernel(p, v, faces, edges, camera=camera)
                    gathered = []

                    def record_gather(*args):
                        gathered.append(tuple(a.copy() for a in args))
                        return gather(*args)

                    with patch.object(o, '_gather_kernel', side_effect=record_gather):
                        actual = o._visibility_arrays(p, v, faces, edges, camera, use_kernel=True, settle=True)
                    self.assertEqual(len(gathered), 1)
                    inputs = gathered[0][:4]
                    output = [a.copy() for a in gathered[0][4:]]
                    twin = [a.copy() for a in output]
                    gather(*inputs, *output)
                    o._gather_numpy(*inputs, *twin)
                    self.assertGreaterEqual(output[-1][0], 0)
                    for a, b in zip(output, twin): self.equal_arrays(a, b)
                    for a, b in zip(result[:4], actual[:4]): self.equal_arrays(a, b)
                    self.assertEqual(result.grid, actual.grid)
                    if index < 3:
                        reference = o._visibility_fallback(p, v, faces, edges, camera=camera)
                        for a, b in zip(result[:4], reference[:4]): self.equal_arrays(a, b)
                        self.assertEqual(result.grid, reference.grid)

    def test_visibility_equals_reference_paths(self):
        rng = np.random.default_rng(117)
        cases = [cube(), torus()]
        for i in range(6):
            cases.append((rng.normal(size=(8, 3)), rng.normal(size=(9, 3)),
                          np.arange(9, dtype=np.int64).reshape(-1, 3),
                          np.array([[0, 1], [2, 3], [4, 5], [6, 7]], dtype=np.int64)))
        p, v, f, e = cube()
        cases.extend(((p, v*0., f, e), (p[:0], v, f[:0], e[:0]), (p, v[:0], f, e)))
        for value in (np.nan, np.inf, -np.inf):
            for which, column in ((0, 2), (1, 2)):
                args = [a.copy() for a in (p, v, f, e)]
                args[which][0, column] = value
                cases.append(tuple(args))
        with np.errstate(all='ignore'):
            for args in cases:
                for camera in (None, 4.):
                    a = o._visibility_kernel(*args, camera=camera)
                    b = o._visibility_fallback(*args, camera=camera)
                    for x, y in zip(a[:4], b[:4]): self.equal_arrays(x, y)
                    self.assertEqual(a.grid, b.grid)
                    c = o._visibility(*args, camera=camera, use_kernel=True, settle='all')
                    for x, y in zip(a[:4], c[:4]): self.equal_arrays(x, y)

    def test_unsorted_edges_sorted(self):
        for p, v, f, e in (cube(), torus()):
            for function in (o._visibility_kernel, o._visibility_fallback):
                a, b = function(p, v, f, e), function(p, v, f, e[::-1])
                for x, y in zip(a[:4], b[:4]): self.equal_arrays(x, y)
                self.assertEqual(a.grid, b.grid)


class KernelSignatureTests(unittest.TestCase):
    def test_visibility_converts_inputs_before_compilation(self):
        if not o.ensure_compiled(60): self.skipTest('Numba kernel unavailable')
        p, v, faces, edges = cube()
        o.cache_clear()
        o.visibility(p.astype(np.float32), v.astype(np.float32), faces.astype(np.int32),
                     edges.astype(np.int32), camera=4.)
        for kernel in (o._setup_kernel, o._raster_rows_kernel,
                       o._classify_edges_kernel, o._settle_kernel, o._prepare_kernel, o._gather_kernel):
            self.assertEqual(len(kernel.signatures), 1)

    def test_read_only_and_strided_inputs_never_compile_again(self):
        """The audio thread must never compile: one signature, whatever arrays the planner passes."""
        if not o.ensure_compiled(): self.skipTest('Numba kernel unavailable')
        v = np.array([[x, y, z] for z in (-1., 1.) for y in (-1., 1.) for x in (-1., 1.)])
        faces = np.array([[0, 1, 3], [0, 3, 2], [4, 5, 7], [4, 7, 6]])
        frozen = np.frombuffer(faces.astype(np.int64).tobytes(), dtype=np.int64).reshape(-1, 3)
        points = np.asfortranarray(v)[:, :]
        edges = np.array([[0, 7], [1, 6]], dtype=np.int32)
        o._visibility_kernel(points, v[::1], frozen, edges)
        o._visibility_kernel(v.astype(np.float32), v, faces.astype(np.int32), edges, camera=4.)
        for kernel in (o._setup_kernel, o._raster_rows_kernel,
                       o._classify_edges_kernel, o._settle_kernel, o._prepare_kernel, o._gather_kernel):
            self.assertEqual(len(kernel.signatures), 1)

class FarSampleTests(unittest.TestCase):
    def test_far_samples_and_a_tiny_occluder_never_overflow(self):
        import warnings
        v = np.array([[0., 0., 0.], [1e-12, 0., 0.], [0., 1e-12, 0.]])
        faces = np.array([[0, 1, 2]])
        points = np.array([[-1e15, 0., 1.], [1e15, 1., 1.], [5., 5., -1.]])
        edges = np.array([[0, 1], [0, 2], [1, 2]])
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            fallback = o._visibility_fallback(points, v, faces, edges)
        if o.ensure_compiled():
            kernel = o._visibility_kernel(points, v, faces, edges)
            for a, b in zip(kernel[:4], fallback[:4]): np.testing.assert_array_equal(a, b)


if __name__ == '__main__':
    unittest.main()
