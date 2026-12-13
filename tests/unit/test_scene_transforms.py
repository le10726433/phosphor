"""World-space scene stacks preserve legacy plans and each part's envelope centre."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np

from phosphor.engine import signal_engine as se, lane_access as lanes, switch_sweep
from phosphor.engine.transforms import (ROTATE, TRANSLATE, PERSPECTIVE, NOISE, SCENE_EXCLUDED,
    OBJECT_AXES, MAX_TRANSFORMS, Param, new_transform, apply_stack, route_positions, noise_curve)
from phosphor.engine.composition import Clip, Project, Note, clip_settings, render_song
from phosphor.engine.cycle_inspection import inspect_cycle
from phosphor.storage.app_files import scene_document, scene_from_document, SCENE_VERSION, SCENE_STACK_VERSION
from tests.unit.golden_scenes import scene


def step(kind, **values):
    result = new_transform(kind, axes=OBJECT_AXES if kind == ROTATE else 'view')
    for name, value in values.items():
        result = result.with_param(name, value if isinstance(value, Param) else Param(value))
    return result


def plan(settings, frame=17, inspect=False):
    fn = se.inspect_plan if inspect else se.scene_plan
    return fn(frame, settings.drawing_hz, settings.shapes, settings.travel_mode, settings.travel_speed,
              settings.motion_time_offset, settings.shape_redraw_count, settings.route_mode, settings.tempo,
              scene_stack=settings.scene_stack)


RZ = np.array([[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]])


class SceneTransformsTests(unittest.TestCase):
    def assertClose(self, a, b): np.testing.assert_allclose(a, b, atol=1e-12)

    def assertExact(self, a, b):
        if isinstance(a, np.ndarray): np.testing.assert_array_equal(a, b)
        elif isinstance(a, tuple):
            self.assertEqual(len(a), len(b))
            for x, y in zip(a, b): self.assertExact(x, y)
        else: self.assertEqual(a, b)

    def test_disabled_is_exact_legacy(self):
        for name in ('cube', 'parametric', 'text'):
            settings = scene(name)
            disabled = replace(settings, scene_stack=(replace(step(ROTATE, x=35., z=90.), enabled=False),))
            for frame in (0, 17, 83): self.assertExact(plan(settings, frame), plan(disabled, frame))
            times = np.arange(128)/settings.sample_rate + .2
            self.assertExact(se.render(times, settings), se.render(times, disabled))

    def test_world_rotation_and_centres(self):
        settings = se.Settings(shapes=(se.Shape(position_x=.5, shape_size=.3),
                                       se.Shape(position_x=-.3, position_y=.2, shape_size=.2)))
        original = plan(settings)
        rotated = plan(replace(settings, scene_stack=(step(ROTATE, z=90.),)))
        self.assertClose(rotated[0], original[0] @ RZ[:2, :2].T)
        self.assertClose(rotated[1], original[1] @ RZ[:2, :2].T)
        self.assertClose(rotated[1][0], [0., .5])

    def test_depth_survives_placement(self):
        rotate, perspective = step(ROTATE, x=90.), step(PERSPECTIVE, distance=4.)
        shape = se.Shape(shape_size=1., transforms=(rotate,))
        a = plan(se.Settings(shapes=(shape,), scene_stack=(perspective,)))
        b = plan(se.Settings(shapes=(replace(shape, transforms=(rotate, perspective)),)))
        for x, y in zip(a[:3], b[:3]): self.assertClose(x, y)

    def test_envelope_shrinks_toward_transformed_centre(self):
        settings = se.Settings(shapes=(se.Shape(position_x=.5, shape_size=.3),),
                               scene_stack=(step(ROTATE, z=90.),))
        times = np.arange(128)/settings.sample_rate
        phase = np.linspace(0., .99, len(times))
        full, centres = se.shape_parts(times, phase, np.ones(len(times)), settings)
        small, small_centres = se.shape_parts(times, phase, np.full(len(times), .2), settings)
        self.assertClose(centres, np.tile([0., .5], (len(times), 1)))
        self.assertExact(centres, small_centres)
        self.assertClose(small, full*.2)
        self.assertClose(se.shape_audio(times, phase, np.full(len(times), .2), settings), small + centres)

    def test_exact_parametric_scene(self):
        base = replace(scene('parametric'), shapes=(replace(scene('parametric').shapes[0], position_x=.5),))
        stack = (step(ROTATE, z=90.), step(TRANSLATE, y=.1))
        transformed = replace(base, scene_stack=stack)
        old, new = plan(base), plan(transformed)
        segments = np.flatnonzero(old[3][0] >= 0)[::7]
        fractions = np.full(len(segments), .37)
        times = np.full(len(segments), 17/base.drawing_hz)
        plain = se.exact_parametric(np.zeros((len(segments), 2)), times, segments, fractions, old[3])
        actual = se.exact_parametric(np.zeros_like(plain), times, segments, fractions, new[3])
        world = np.column_stack((plain + [.5, 0.], np.zeros(len(plain))))
        expected = apply_stack(world, stack, times[0])[0][:, :2] - new[1][0]
        self.assertClose(actual, expected)

    def test_positions_restart_for_each_part(self):
        circle = replace(scene('parametric').shapes[0].plot, x='cos(tau*s)', y='sin(tau*s)', z='0', variables=())
        base = se.Settings(shapes=tuple(replace(scene('parametric').shapes[0], plot=circle, position_x=x)
                                       for x in (-.5, .5)))
        moved = replace(base, scene_stack=(step(TRANSLATE, y=Param(0., 's')),))
        old, provenance = plan(base, inspect=True)
        new = plan(moved)
        for i, shape in enumerate(base.shapes):
            v = se.parametric_points(shape.plot, 17/base.drawing_hz, base.tempo)
            _, route, _ = se.parametric_graph(se.PARAMETRIC_STEPS)
            v = se.posed_object(17/base.drawing_hz, shape, v, include_depth=True)[0]*shape.shape_size
            s = route_positions(v, route)
            hit = provenance.part_of == i
            displacement = (new[0]+new[1] - old[0]-old[1])[hit]
            self.assertClose(displacement[:, 1], s[provenance.vertex_of[hit]])
            self.assertClose(displacement[0, 1], 0.)
            self.assertClose(displacement[provenance.vertex_of[hit] == len(v)-1, 1], 1.)

    def test_scene_noise_adds_world_intensity(self):
        own, shared = step(NOISE, intensity=.1), step(NOISE, intensity=.2)
        settings = se.Settings(shapes=(se.Shape(position_x=-.5, shape_size=.4, transforms=(own,)),
                                       se.Shape(position_x=.5, shape_size=.3)), scene_stack=(shared,))
        result, provenance = plan(settings, inspect=True)
        noise = result[4]
        for i, amount in enumerate((.24, .2)):
            self.assertClose(noise[0][provenance.part_of == i], amount)
        self.assertEqual(noise[2], (noise_curve((shared,)),))

    def test_one_batched_call_includes_centres(self):
        stack = (step(ROTATE, y=30.), step(PERSPECTIVE, distance=4.))
        settings = se.Settings(shapes=(se.Shape(), se.Shape(position_x=.5)), scene_stack=stack)
        captured = []
        real = se.apply_scene_stack
        def capture(points, steps, *args, **kwargs):
            captured.append(points.copy())
            return real(points, steps, *args, **kwargs)
        with patch.object(se, 'apply_scene_stack', capture): plan(settings, inspect=True)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].shape[1], 3)
        self.assertClose(captured[0][-2:], [[0., 0., 0.], [.5, 0., 0.]])

    def test_scene_format_and_validation(self):
        empty = scene_document(se.Settings(), 'drawing', '')
        self.assertEqual(empty['version'], SCENE_VERSION)
        self.assertNotIn('stack', empty)
        settings = replace(scene('cube'), scene_stack=(step(ROTATE, y=30.), step(PERSPECTIVE, distance=4.)))
        document = scene_document(settings, 'drawing', '')
        self.assertEqual(scene_from_document(document)[0], settings)
        with self.assertRaisesRegex(ValueError, 'Scene transforms require'):
            scene_from_document(dict(document, version=SCENE_STACK_VERSION-1))
        with self.assertRaises(ValueError): scene_from_document(dict(document, stack={}))
        for kind in SCENE_EXCLUDED:
            with self.assertRaises(ValueError): se.validate(replace(settings, scene_stack=(new_transform(kind),)))
        on = replace(step(ROTATE), on=Param(1., points=((0., 1., 'hold'),)))
        with self.assertRaises(ValueError): se.validate(replace(settings, scene_stack=(on,)))
        with self.assertRaises(ValueError): se.validate(replace(settings, scene_stack=(step(ROTATE),)*(MAX_TRANSFORMS+1)))
        with self.assertRaises(ValueError): se.validate(replace(settings, scene_stack=(step(ROTATE, y=Param(0., 'unknown')),)))

    def test_scene_lanes_and_clip_clock(self):
        clip = Clip(4., 4., se.Settings(shapes=(se.Shape(position_x=.4),), scene_stack=(step(ROTATE, y=90.),)), 'drawing', local_time=False)
        key = ('scene_transform', 0, 'y')
        self.assertEqual(lanes.automatable(clip)[0][0], 'scene_transform')
        self.assertLess(lanes.automatable(clip).index(key), lanes.automatable(clip).index(('on', 0)))
        points = ((0., 0., 'linear'), (4., 1., 'linear'))
        automated = lanes.set_points(clip, key, points)
        self.assertEqual(lanes.get_points(automated, key), points)
        self.assertEqual(lanes.static_value(automated, key), 90.)
        self.assertEqual(lanes.label(automated, key), 'Rotate Y (°)')
        self.assertEqual(lanes.block_of(key), ('scene_transform', 0))
        self.assertEqual(lanes.blocks(automated)[0].title, 'Scene › 1. Rotate')
        baked = clip_settings(automated, se.Settings(), 120.)
        self.assertEqual(baked.scene_stack[0].param('y').clock, (.5, 2.))
        times = 2.2 + np.arange(128)/48000.
        song = Project(clips=(clip,), notes=(Note(4., 4., 60),))
        self.assertFalse(np.array_equal(render_song(times, song, se.Settings()),
                                       render_song(times, replace(song, clips=(automated,)), se.Settings())))

    def test_signature_and_frame_and_provenance(self):
        rotate = step(ROTATE, z=90.)
        self.assertNotEqual(switch_sweep.signature((), (rotate,)),
                            switch_sweep.signature((), (replace(rotate, enabled=False),)))
        settings = se.Settings(shapes=(se.Shape(),), scene_stack=(rotate, step(PERSPECTIVE, distance=4.)))
        origin, axes = se.scene_frame(.3, settings)
        self.assertClose(origin, np.zeros(3)); self.assertClose(axes, RZ)
        self.assertClose(se.scene_frame(.3, se.Settings())[1], np.eye(3))
        _, provenance = plan(settings, inspect=True)
        self.assertEqual(provenance.scene_steps, (ROTATE, PERSPECTIVE))
        self.assertEqual(inspect_cycle(settings, .3, 110.).scene_steps, provenance.scene_steps)




class FoldedSceneStackTests(unittest.TestCase):
    """apply_scene_stack folds the leading linear steps into one affine map: same points and frame
    as apply_stack, for every linear kind, both axes and time-varying values."""

    def test_matches_apply_stack(self):
        from phosphor.engine.transforms import (apply_scene_stack, apply_stack, new_transform, ROTATE, SPIN, TRANSLATE,
                                                SCALE, SHEAR, MIRROR, PERSPECTIVE, OBJECT_AXES, VIEW_AXES, Param)
        def step(kind, axes=VIEW_AXES, **values):
            result = new_transform(kind, axes=axes)
            for name, value in values.items():
                result = result.with_param(name, value if isinstance(value, Param) else Param(value))
            return result
        points = np.random.default_rng(3).normal(size=(50, 3))
        stacks = (
            (step(TRANSLATE, x=.3, y=-.2), step(ROTATE, OBJECT_AXES, x=35., y=50., z=-20.)),
            (step(ROTATE, x=30.), step(SPIN, OBJECT_AXES, y=.25), step(SCALE, x=2., y=.5, z=1.5)),
            (step(SHEAR, xy=.4, zx=-.3), step(MIRROR, x=1.), step(ROTATE, OBJECT_AXES, z=Param(0., '30*t'))),
            (step(TRANSLATE, x=Param(0., '0.1*p')), step(ROTATE, OBJECT_AXES, y=40.), step(PERSPECTIVE),
             step(ROTATE, OBJECT_AXES, x=25.)),  # Object step after the folded run uses its frame.
            (step(ROTATE, z=Param(0., '90*x')), step(TRANSLATE, x=1.)),  # Nothing folds: per point.
        )
        for stack in stacks:
            for t in (0., .7):
                with self.subTest(kinds=[s.kind for s in stack], t=t):
                    folded, _ = apply_scene_stack(points, stack, t, None, 100.)
                    plain, _ = apply_stack(points, stack, t, None, 100.)
                    np.testing.assert_allclose(folded, plain, atol=1e-12)



class ReviewFixTests(unittest.TestCase):
    """Gemini review (RX2): undo keeps the scene stack, equation s, disabled steps."""

    def test_undo_restores_the_scene_stack(self):
        from phosphor.editor.history import LIVE_FIELDS, with_live
        self.assertNotIn('scene_stack', LIVE_FIELDS)
        before, after = se.Settings(), se.Settings(scene_stack=(step(ROTATE, z=45.),))
        self.assertEqual(with_live(before, after).scene_stack, ())

    def test_equation_s_matches_exact_evaluation(self):
        from phosphor.engine.function_plot import FunctionPlot
        shape = se.Shape(solid=se.PARAMETRIC_OBJECT, plot=FunctionPlot(x='s - 0.5', y='0', z='0'))
        settings = se.Settings(shapes=(shape,), scene_stack=(step(TRANSLATE, y=se.Param(0., 's')),))
        local, centres = plan(settings)[:2]
        world = local + centres
        # The last drawn point of the curve sits at s = 1, as exact_parametric evaluates it.
        self.assertAlmostEqual(world[:, 1].max(), 1., places=9)

    def test_disabled_steps_are_skipped(self):
        from phosphor.engine.transforms import apply_scene_stack
        off = replace(step(ROTATE, z=45.), enabled=False)
        moved, _ = apply_scene_stack([[1., 0., 0.]], (off,), 0.)
        np.testing.assert_allclose(moved, [[1., 0., 0.]])


    def test_quick_add_lists_the_object_step_before_the_scene_step(self):
        # Typing a kind and pressing Enter adds the object step, as before RX2 (smoke_hc_v093).
        from phosphor.editor.quick_add import collect_entries, filter_entries, FILTER_TRANSFORMS
        top = filter_entries(collect_entries(), 'spin', FILTER_TRANSFORMS)[:2]
        self.assertEqual([(e.label, e.action) for e in top], [('Spin', 'transform'), ('Spin (scene)', 'scene_transform')])

if __name__ == '__main__': unittest.main()
