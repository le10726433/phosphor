"""Self-occlusion is route metadata; hidden traversals consume no cycle time."""
import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from phosphor.engine import signal_engine as se, occlusion as oc
from phosphor.engine.cycle_inspection import inspect_cycle
from phosphor.engine.corner_dwell import corner_positions
from phosphor.engine.hidden_lines import occluder_rest
from phosphor.engine.model_object import Model, MODEL_OBJECT
from phosphor.engine.scene_path import TRAVEL_MODES
from phosphor.engine.transforms import new_transform, Param, POINTIFY, NoiseOptions, apply_scene_stack


def step(kind, **params):
    result = new_transform(kind)
    for name, value in params.items(): result = result.with_param(name, Param(value))
    return result


def cube(**kwargs):
    return se.Shape(solid='Cube', hidden_lines=True,
                    transforms=(step('Rotate', x=25), step('Rotate', y=40)), **kwargs)


def plan(*shapes, mode='No changes', speed=8., frame=0, scene_stack=(), redraw=1):
    return se.scene_plan(frame, 60., shapes, mode, speed, shape_redraw_count=redraw, scene_stack=scene_stack)


class HiddenPlannerTests(unittest.TestCase):
    def recorded_plan(self, shape, **kwargs):
        calls = []
        real = oc.visibility
        def record(*args):
            result = real(*args)
            calls.append((args, result))
            return result
        se.scene_plan.cache_clear()
        with patch('phosphor.engine.occlusion.visibility', side_effect=record):
            result = plan(shape, **kwargs)
        self.assertEqual(len(calls), 1)
        return result, calls[0]

    def equal_visibility(self, a, b):
        self.assertEqual(len(a[0]), len(b[0]))
        for x, y in zip(a[0][:5], b[0][:5]): np.testing.assert_array_equal(x, y)
        self.assertEqual(a[0][5:], b[0][5:])  # The owner key (HL1b) is the same object's.
        for name in ('keys', 'start', 'fractions', 'hidden'):
            np.testing.assert_array_equal(getattr(a[1], name), getattr(b[1], name))

    def test_wobble_hides_on_the_pose_without_wobble(self):
        wobble = replace(new_transform('Noise'), noise=NoiseOptions(rate='Wobble'))
        base = cube()
        grid = replace(base, transforms=(*base.transforms, new_transform('Gridify')))
        window = replace(base, path_start=Param(.17), path_trace=Param(.25))
        reading = new_transform('Translate').with_param('x', Param(0., expression='0.1*s'))
        positioned = replace(base, transforms=(*base.transforms, reading))
        for shape, scene, in_scene in ((base, (), False), (grid, (), False), (window, (), False),
                                        (window, (), True), (window, (step('Translate', x=.2),), False),
                                        (positioned, (), False), (base, (reading,), True),
                                        (base, (), True), (base, (step('Translate', x=.2),), True)):
            noisy = shape if in_scene else replace(shape, transforms=(*shape.transforms, wobble))
            noisy_scene = (*scene, wobble) if in_scene else scene
            for frame in (0, 30, 60):
                with self.subTest(shape=shape, scene=scene, frame=frame):
                    actual, received = self.recorded_plan(noisy, frame=frame, scene_stack=noisy_scene)
                    expected, reference = self.recorded_plan(shape, frame=frame, scene_stack=scene)
                    if shape is window:
                        # The window follows the drawn arc; reuse its interpolation weights.
                        trimmed = []
                        real_trim = se.trim_route
                        def trim(*args):
                            result = real_trim(*args)
                            trimmed.append(result)
                            return result
                        with patch('phosphor.engine.signal_engine.trim_route', side_effect=trim):
                            self.recorded_plan(noisy, frame=frame, scene_stack=noisy_scene)
                        def same_cut(v, *args):
                            _, route, edges, conn, cuts = trimmed[0]
                            return np.vstack((v, [v[i]+f*(v[j]-v[i]) for i,j,f in cuts])), route, edges, conn, cuts
                        with patch('phosphor.engine.signal_engine.trim_route', side_effect=same_cut):
                            expected, reference = self.recorded_plan(shape, frame=frame, scene_stack=scene)
                    self.equal_visibility(received, reference)
                    self.assertFalse(np.array_equal(actual[0], expected[0]))

    def test_wobble_keeps_perspective_camera(self):
        wobble = replace(new_transform('Noise'), noise=NoiseOptions(rate='Wobble'))
        shape = se.Shape(solid='Cube', hidden_lines=True, shape_size=.4, transforms=(new_transform('Perspective'),))
        raw, edges, _ = se.shape_geometry(shape)
        front = np.asarray(edges)[np.all(raw[np.asarray(edges)][:,:,2] == raw[:,2].max(), axis=1)]
        for noisy, scene in ((replace(shape, transforms=(*shape.transforms, wobble)), ()), (shape, (wobble,))):
            _, (args, splits) = self.recorded_plan(noisy, scene_stack=scene)
            self.assertIsInstance(args[4], (float, int))
            self.assertFalse(oc.visibility(*args[:3], front, args[4]).hidden.any())

    def test_wobble_then_fourier_takes_todays_path(self):
        wobble = replace(new_transform('Noise'), noise=NoiseOptions(rate='Wobble'))
        base = cube()
        shape = replace(base, transforms=(*base.transforms, wobble, new_transform('Fourier')))
        for frame in (0, 30):
            actual, received = self.recorded_plan(shape, frame=frame)
            with patch('phosphor.engine.signal_engine._wobble_free', return_value=None):
                expected, reference = self.recorded_plan(shape, frame=frame)
            self.equal_visibility(received, reference)
            self.equal_plan(actual, expected)
            self.assertIsNone(se._wobble_free(shape, (wobble,)))

    def test_still_wobble_hits_visibility_cache(self):
        wobble = replace(new_transform('Noise'), noise=NoiseOptions(rate='Wobble'))
        base = cube()
        shape = replace(base, transforms=(*base.transforms, wobble))
        oc.cache_clear()
        for frame in range(6): self.recorded_plan(shape, frame=frame)
        info = oc.cache_info()
        self.assertEqual(info['misses'], 1)
        self.assertEqual(info['hits'], 5)

    def test_no_wobble_is_untouched(self):
        base = cube()
        for shape, scene in ((base, ()), (replace(base, transforms=(*base.transforms, new_transform('Gridify'))), ()),
                             (replace(base, path_start=Param(.17), path_trace=Param(.25)), ()),
                             (base, (step('Translate', x=.2),)),
                             (replace(base, transforms=(*base.transforms, new_transform('Noise'))), ())):
            results = []
            real = se._wobble_free
            def record(*args):
                result = real(*args)
                results.append(result)
                return result
            with patch('phosphor.engine.signal_engine._wobble_free', side_effect=record):
                actual, received = self.recorded_plan(shape, scene_stack=scene)
            self.assertEqual(results, [None])
            with patch('phosphor.engine.signal_engine._wobble_free', return_value=None):
                expected, reference = self.recorded_plan(shape, scene_stack=scene)
            self.equal_plan(actual, expected)
            self.equal_visibility(received, reference)

    def equal_plan(self, a, b):
        self.assertEqual(len(a), 7)
        def equal(x, y):
            if isinstance(x, np.ndarray): np.testing.assert_array_equal(x, y)
            elif isinstance(x, (tuple, list)):
                self.assertEqual(len(x), len(y))
                for first, second in zip(x, y): equal(first, second)
            else: self.assertEqual(x, y)
        for x, y in zip(a, b): equal(x, y)

    def test_hide_off_is_exact_and_does_no_occlusion_work(self):
        model = Model(vertices=((-1.,0.,0.), (1.,0.,0.)), edges=((0,1),))
        raw, edges, _ = se.shape_geometry(cube())
        occ, faces = occluder_rest(cube())
        ov, ot = Model.encode_occluder(occ,faces)
        surfaced = Model(vertices=tuple(map(tuple,raw)),edges=tuple(map(tuple,edges)),occluder_vertices=ov,occluder_triangles=ot)
        for shape in (cube(), se.Shape(solid=MODEL_OBJECT, model=surfaced), se.Shape(solid=MODEL_OBJECT, model=model)):
            for scene in ((), (step('Translate', x=.2),)):
                off = replace(shape, hidden_lines=False)
                with patch('phosphor.engine.hidden_lines.hides', return_value=False):
                    expected = se.inspect_plan(0,60.,(shape,), 'No changes',8.,scene_stack=scene)[0]
                with patch('phosphor.engine.occlusion.visibility', side_effect=AssertionError('Hide off')):
                    actual = plan(off, scene_stack=scene)
                self.equal_plan(actual, expected)
                self.assertIsNone(actual[6])
        self.equal_plan(plan(replace(shape, hidden_lines=True)), plan(off))

    def test_back_edges_take_zero_time(self):
        shape = cube()
        p = plan(shape)
        self.assertTrue(p[6].any())
        self.assertFalse(p[6].flags.writeable)
        np.testing.assert_array_equal(np.diff(p[2])[p[6]], 0.)
        lengths = np.linalg.norm(np.diff(p[0]+p[1], axis=0), axis=1)
        self.assertAlmostEqual(p[2][-1], lengths[~p[6]].sum())
        _, prov = se.inspect_plan(0,60.,(shape,), 'No changes',8.)
        edges = np.sort(np.column_stack((prov.vertex_of[:-1], prov.vertex_of[1:])),axis=1)
        self.assertEqual(len(np.unique(edges[p[6]],axis=0)), 3)
        self.assertEqual(len(se.planned_path(0,60.,(shape,), 'No changes',8.)),3)

    def test_all_travel_modes_and_redraw(self):
        shapes = (cube(position_x=-2), cube(position_x=2))
        for mode in TRAVEL_MODES:
            for speed in (8., float('inf')):
                p, prov = se.inspect_plan(0,60.,shapes,mode,speed,shape_redraw_count=3)
                np.testing.assert_array_equal(np.diff(p[2])[p[6]], 0.)
                lengths = np.linalg.norm(np.diff(p[0]+p[1],axis=0),axis=1)
                expected = lengths[prov.travel] / speed if mode == 'Faster travel' else lengths[prov.travel]
                np.testing.assert_allclose(np.diff(p[2])[prov.travel],expected,atol=1e-12)
                self.assertTrue(np.any(p[6] & (prov.vertex_of[:-1] > prov.vertex_of[1:])))

    def test_path_window_keeps_xy_arc(self):
        for trace in (.25, -.4):
            shape = replace(cube(), path_start=Param(.17), path_trace=Param(trace))
            off, off_prov = se.inspect_plan(0,60.,(replace(shape, hidden_lines=False),), 'No changes',8.)
            on, provenance = se.inspect_plan(0,60.,(shape,), 'No changes',8.)
            # Cut vertices are appended to the eight original cube vertices.
            for vertex in (8,9):
                np.testing.assert_allclose(on[0][provenance.vertex_of == vertex][0], off[0][off_prov.vertex_of == vertex][0], atol=1e-12)

    def test_camera_and_scene_affine_maps(self):
        perspective = new_transform('Perspective')
        shape = se.Shape(solid='Cube', hidden_lines=True, shape_size=.4, transforms=(perspective,))
        self.assertAlmostEqual(se.perspective_camera(shape, shape.transforms,0,120.,{},(),(0,0)),1.2)
        tilted = (perspective, step('Rotate',x=25))
        self.assertIsNone(se.perspective_camera(shape,tilted,0,120.,{},(),(0,0)))
        for scene in ((), (step('Translate', x=.2),), (step('Rotate',z=30),), (step('Rotate',x=20),)):
            p = plan(shape,scene_stack=scene)
            self.assertTrue(np.isfinite(p[2]).all())
            if p[6] is not None: np.testing.assert_array_equal(np.diff(p[2])[p[6]],0.)
            raw, edges, _ = se.shape_geometry(shape)
            edges = np.asarray(edges)
            occ, faces = occluder_rest(shape)
            front = edges[np.all(raw[np.asarray(edges)][:,:,2] == raw[:,2].max(),axis=1)]
            v = se.posed_object(0.,shape,raw,include_depth=True)[0] * shape.shape_size
            o = se.posed_object(0.,shape,occ,include_depth=True,animate=False)[0] * shape.shape_size
            if scene:
                v = apply_scene_stack(v,scene,0.)[0]; o = apply_scene_stack(o,scene,0.)[0]
            camera = se.perspective_camera(shape,shape.transforms,0.,120.,{},scene,(0,0))
            self.assertFalse(oc._visibility_fallback(v,o,faces,front,camera).hidden.any())

    def test_topology_copies_pose_occluder(self):
        for kind in ('Gridify','Radial array','Kaleidoscope','Echo'):
            shape = cube()
            shape = replace(shape,transforms=(*shape.transforms,new_transform(kind)))
            p = plan(shape)
            self.assertTrue(p[6].any(),kind)
            np.testing.assert_array_equal(np.diff(p[2])[p[6]],0.)

    def test_redraw_budget_uses_unsplit_routes_at_later_poses(self):
        shapes = (cube(position_x=-2, spin_y=.3), cube(position_x=2,spin_x=.2))
        # Each cube has sixteen unsplit steps. Two parts at 8191 passes fit the budget.
        for frame in (0,41):
            p = plan(*shapes,frame=frame,redraw=8191)
            self.assertTrue(p[6].any())
            np.testing.assert_array_equal(np.diff(p[2])[p[6]],0.)

    def test_animated_model_uses_occluder_frame_without_replacing_its_points(self):
        from tests.unit.test_model_animation import model
        shape = se.Shape(solid=MODEL_OBJECT,model=model(),hidden_lines=True)
        a, b = plan(shape), plan(shape,frame=15)
        self.assertFalse(np.array_equal(a[0],b[0]))
        for p in (a,b):
            self.assertTrue(np.isfinite(p[2]).all())
            self.assertIsNotNone(p[6])
            np.testing.assert_array_equal(np.diff(p[2])[p[6]],0.)

    def test_surface_less_replace_leftovers_are_inert(self):
        from phosphor.engine.function_plot import FunctionPlot
        for shape in (se.Shape(solid=se.PARAMETRIC_OBJECT,plot=FunctionPlot()), se.Shape(solid=se.TEXT_OBJECT),
                      se.Shape(solid='Octant sphere'),
                      se.Shape(solid=MODEL_OBJECT,model=Model(vertices=((0.,0.,0.),(1.,0.,0.)),edges=((0,1),)))):
            on, off = plan(replace(shape,hidden_lines=True)), plan(replace(shape,hidden_lines=False))
            for a,b in zip(on[:3],off[:3]): np.testing.assert_array_equal(a,b)
            self.assertIsNone(on[6])
            times, phases = np.arange(100)/48000, np.arange(100)/100
            np.testing.assert_array_equal(se._beam(on,times,phases,440.,se.Settings()),
                                          se._beam(off,times,phases,440.,se.Settings()))

    def test_noise_points_and_corner_inspection(self):
        shape = cube()
        for rate in ('Sample','Wobble'):
            noise = replace(new_transform('Noise'),noise=NoiseOptions(rate=rate))
            noisy = replace(shape,transforms=(*shape.transforms,noise))
            p = plan(noisy)
            if rate == 'Sample': self.assertTrue(p[4][3][p[6]].all())
            samples = se._beam(p,np.arange(100)/48000,np.arange(100)/100,440.,se.Settings())
            self.assertTrue(np.isfinite(samples).all())
        points = replace(shape,transforms=(*shape.transforms,new_transform(POINTIFY)))
        self.assertEqual(plan(points)[5][0][2],plan(replace(points,hidden_lines=False))[5][0][2])
        p = plan(shape)
        corners = corner_positions(p[0],p[1],p[2],p[6])
        indices = np.searchsorted(p[2],corners*p[2][-1],side='right')-1
        self.assertFalse(p[6][indices].any())
        before = se.scene_plan.cache_info()
        inspection = inspect_cycle(se.Settings(shapes=(shape,)),0.,440.)
        self.assertEqual(se.scene_plan.cache_info(),before)
        self.assertTrue(inspection.hidden.any())
        self.assertEqual(inspection.shares[0].samples,inspection.count)

    def test_all_hidden_is_absent_and_objects_do_not_hide_each_other(self):
        shape = se.Shape(solid='Cube',hidden_lines=True)
        occ = np.array([[-10,-10,10],[10,-10,10],[10,10,10],[-10,10,10]],dtype=float)
        faces = np.array([[0,1,2],[0,2,3]])
        vertices, edges, _ = se.shape_geometry(shape)
        encoded_points, encoded_faces = Model.encode_occluder(occ,faces)
        model = Model(vertices=tuple(map(tuple,vertices)), edges=tuple(map(tuple,edges)),
                      occluder_vertices=encoded_points,occluder_triangles=encoded_faces)
        hidden_model = se.Shape(solid=MODEL_OBJECT,model=model,hidden_lines=True)
        p, prov = se.inspect_plan(0,60.,(hidden_model,), 'No changes',8.)
        self.assertEqual(prov.absent,((0,'hidden'),))
        self.assertIsNone(p[6])
        np.testing.assert_array_equal(p[0],np.zeros((2,2)))
        inspection = inspect_cycle(se.Settings(shapes=(hidden_model,)),0.,440.)
        self.assertEqual(inspection.shares,())
        p, prov = se.inspect_plan(0,60.,(shape,shape), 'No changes',8.)
        self.assertEqual(len(prov.part_shape),2)

    def test_reference_and_kernel_plans_agree(self):
        shape = cube()
        with patch('phosphor.engine.occlusion.visibility',oc._visibility_fallback):
            reference = se.inspect_plan(0,60.,(shape,), 'No changes',8.)[0]
        if oc.ensure_compiled(30):
            with patch('phosphor.engine.occlusion.visibility',oc._visibility_kernel):
                compiled = se.inspect_plan(0,60.,(shape,), 'No changes',8.)[0]
            self.equal_plan(reference,compiled)


if __name__ == '__main__': unittest.main()
