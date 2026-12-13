"""Object rotations track a rigid frame while legacy View points stay unchanged."""
from tests.unit.scene_versions import downgrade
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from phosphor.engine.transforms import (
    ROTATE, SPIN, TRANSLATE, SCALE, SHEAR, MIRROR, PERSPECTIVE, TWIST,
    SUBDIVIDE, OBJECT_AXES, VIEW_AXES, Param, Transform, new_transform,
    apply_stack, apply_topology_stack,
)
from phosphor.engine.signal_engine import Shape, Settings, _final_pose, object_frame, posed_object
from phosphor.storage.app_files import AXES_VERSION, scene_document, scene_from_document, SCENE_VERSION
from phosphor.engine.transform_presets import make_preset, STEP
from phosphor.storage.transform_presets import read_transform_presets, write_transform_presets
from tests.unit.golden_scenes import scene


def step(kind, axes=VIEW_AXES, **values):
    result = new_transform(kind, axes=axes)
    for name, value in values.items(): result = result.with_param(name, value if isinstance(value, Param) else Param(value))
    return result


RX = np.array([[1., 0, 0], [0, 0, -1], [0, 1, 0]])
RY = np.array([[0., 0, 1], [0, 1, 0], [-1, 0, 0]])
RZ = np.array([[0., -1, 0], [1, 0, 0], [0, 0, 1]])
POINTS = np.vstack((np.eye(3), -np.eye(3)))


class ObjectAxesTests(unittest.TestCase):
    def assertClose(self, actual, expected): np.testing.assert_allclose(actual, expected, atol=1e-12)

    def run_stack(self, stack, points=POINTS, t=1.):
        frame = []
        posed, _ = apply_stack(points, stack, t, frame_out=frame)
        return posed, frame

    def test_pivot_and_intrinsic(self):
        move = step(TRANSLATE, x=1.)
        self.assertClose(self.run_stack((move, step(ROTATE, OBJECT_AXES, z=90.)))[0].mean(0), [1, 0, 0])
        self.assertClose(self.run_stack((move, step(ROTATE, z=90.)))[0].mean(0), [0, 1, 0])
        obj = self.run_stack((step(ROTATE, OBJECT_AXES, x=90., y=90.),))[0]
        self.assertClose(obj, POINTS @ (RX @ RY).T)
        self.assertFalse(np.allclose(obj, self.run_stack((step(ROTATE, x=90., y=90.),))[0]))

    def test_scale_shear_mirror(self):
        rotate = step(ROTATE, OBJECT_AXES, z=90.)
        _, (o, Q) = self.run_stack((step(SCALE, x=2.), rotate))
        self.assertClose(o, np.zeros(3)); self.assertClose(Q, RZ)
        pts, (o, Q) = self.run_stack((step(TRANSLATE, x=1.), step(SCALE, x=2., y=2., z=2.), rotate))
        self.assertClose(o, [2, 0, 0]); self.assertClose(pts.mean(0), o)
        _, (o, Q) = self.run_stack((step(TRANSLATE, x=1., y=2.), step(SHEAR, xy=.5)))
        self.assertClose(o, [2, 2, 0]); self.assertClose(Q, np.eye(3))
        _, (o, Q) = self.run_stack((step(TRANSLATE, x=1.), step(MIRROR, x=1.)))
        self.assertClose(o, [-1, 0, 0]); self.assertClose(Q, np.eye(3))

    def test_tilted_spin(self):
        a = np.deg2rad(30.)
        tilt = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
        pts, (o, Q) = self.run_stack((step(ROTATE, x=30.), step(SPIN, OBJECT_AXES, y=.25)))
        self.assertClose(Q, tilt @ RY); self.assertClose(pts, POINTS @ (tilt @ RY).T)

    def test_nonrigid_frames(self):
        # Seeded with a moved and turned frame, so "kept" differs from "reset to identity".
        seed = (step(TRANSLATE, x=1.), step(ROTATE, z=90.))
        _, (o0, Q0) = self.run_stack(seed)
        for transform in (step(ROTATE, z=Param(0., '90*x')), step(ROTATE, OBJECT_AXES, z=Param(0., '90*x')),
                          step(TRANSLATE, y=Param(0., '0.1*s')), step(PERSPECTIVE), step(TWIST, z=45.)):
            _, (o, Q) = self.run_stack(seed + (transform,))
            self.assertClose(o, o0); self.assertClose(Q, Q0)

    def test_time_expressions_move_the_frame(self):
        """Gemini review: t, p and variables are one value per pose frame, so they move the frame."""
        from phosphor.engine.transforms import MOTION_PATH
        orbit = new_transform(MOTION_PATH)  # The Orbit preset: x(t), y(t) read t only.
        for t in (0., 1.3):
            posed, (o, Q) = self.run_stack((orbit, step(ROTATE, OBJECT_AXES, z=90.)), t=t)
            moved, _ = apply_stack(np.zeros((1, 3)), (orbit,), t)
            self.assertClose(o, moved[0]); self.assertClose(posed.mean(0), moved[0])  # Spins in place.
        _, (o, Q) = self.run_stack((step(ROTATE, z=Param(0., '90*t')),), t=1.)
        self.assertClose(Q, RZ)
        _, (o, Q) = self.run_stack((step(SCALE, x=Param(1., '1 + p')), step(TRANSLATE, x=1.)), t=.5)
        self.assertClose(o, [1, 0, 0])
        frame = []
        apply_stack(np.zeros((1, 3)), (step(TRANSLATE, x=Param(0., 'a')),), 0., values={'a': .7}, frame_out=frame)
        self.assertClose(frame[0], [.7, 0, 0])

    def test_topology_frame(self):
        stack = (step(TRANSLATE, x=1.), step(ROTATE, OBJECT_AXES, z=90.))
        frame = []
        apply_topology_stack(POINTS, np.arange(6), [(i, i+1) for i in range(5)], (),
                             (stack[0], step(SUBDIVIDE, pieces=2.), stack[1]), 1., frame_out=frame)
        expected = self.run_stack(stack)[1]
        for a, b in zip(frame, expected): self.assertClose(a, b)

    def test_placement_and_follow(self):
        shape = Shape(rotation_axes=OBJECT_AXES, rotation_x=90., rotation_y=90.)
        o, Q = np.array([1., 2., 0.]), RZ
        points = POINTS @ Q.T + o
        expected = o + POINTS @ (RX @ RY).T @ Q.T
        self.assertClose(_final_pose(0., shape, points, (o, Q)), expected)
        self.assertClose(_final_pose(0., replace(shape, follow_turn=90.), points, (o, Q)), expected @ RZ.T)
        _, axes = object_frame(0., replace(shape, follow_turn=90.))
        self.assertClose(axes[:, 2], RZ @ (RX @ RY)[:, 2])

    def test_object_frame(self):
        shape = Shape(transforms=(step(TRANSLATE, x=1.), step(ROTATE, OBJECT_AXES, z=90.),
                                  step(SCALE, x=2., y=2., z=2.)), rotation_z=90.)
        o, Q = object_frame(0., shape)
        self.assertClose(o, [0., 2., 0.]); self.assertClose(Q, RZ @ RZ)

    def test_parametric_and_animation(self):
        for name, transform in (('parametric', step(ROTATE, OBJECT_AXES, x=35., y=50.)),
                                ('animated_model', step(SPIN, OBJECT_AXES, x=.1, y=.25))):
            shape = scene(name).shapes[0]
            obj, _ = posed_object(.4, replace(shape, transforms=(transform,)), include_depth=True)
            view, _ = posed_object(.4, replace(shape, transforms=(replace(transform, axes=VIEW_AXES),)), include_depth=True)
            self.assertTrue(np.isfinite(obj).all()); self.assertFalse(np.allclose(obj, view))

    def test_transform_format(self):
        self.assertNotIn('axes', step(ROTATE).document())
        obj = step(ROTATE, OBJECT_AXES, z=90.)
        self.assertEqual(Transform.read(obj.document()), obj)
        with self.assertRaises(ValueError): Transform.read(dict(step(TRANSLATE).document(), axes=OBJECT_AXES))
        with self.assertRaises(ValueError): Transform.read(dict(step(ROTATE).document(), axes='invalid'))

    def test_scene_format(self):
        document = scene_document(Settings(shapes=(Shape(),)), 'drawing', '')
        self.assertEqual(document['version'], SCENE_VERSION)
        self.assertNotIn('rotation_axes', document['shapes'][0])
        self.assertNotIn('follow_turn', document['shapes'][0])
        self.assertEqual(scene_from_document(document)[0].shapes[0].rotation_axes, VIEW_AXES)
        obj = Shape(rotation_axes=OBJECT_AXES, transforms=(step(ROTATE, OBJECT_AXES),))
        restored = scene_from_document(scene_document(Settings(shapes=(obj,)), 'drawing', ''))[0].shapes[0]
        self.assertEqual(restored.rotation_axes, OBJECT_AXES)
        self.assertEqual(restored.transforms[0].axes, OBJECT_AXES)
        for key, value in (('rotation_axes', OBJECT_AXES), ('transforms', [step(ROTATE, OBJECT_AXES).document()])):
            bad = dict(downgrade(document, AXES_VERSION - 1), shapes=[dict(document['shapes'][0], **{key: value})])
            with self.assertRaisesRegex(ValueError, 'Object axes require'): scene_from_document(bad)
        bad = dict(document, shapes=[dict(document['shapes'][0], follow_turn=1.)])
        with self.assertRaisesRegex(ValueError, 'runtime only'): scene_from_document(bad)
        saved = scene_document(Settings(shapes=(Shape(follow_turn=20.),)), 'drawing', '')
        self.assertNotIn('follow_turn', saved['shapes'][0])

    def test_old_files_refuse_axes(self):
        from phosphor.engine.composition import Clip, Project
        from phosphor.storage.project_files import project_document, project_from_document
        clip_scene = Settings(shapes=(Shape(transforms=(step(ROTATE, OBJECT_AXES),)),))
        document = project_document(Project(clips=(Clip(0., 4., clip_scene, 'drawing'),)))
        document['clips'][0]['scene'] = downgrade(document['clips'][0]['scene'], AXES_VERSION - 1)
        with self.assertRaisesRegex(ValueError, 'Object axes require'): project_from_document(document)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'presets.json'
            write_transform_presets({'Turn': make_preset(STEP, (step(ROTATE, OBJECT_AXES),))}, path)
            data = json.loads(path.read_text()); data['version'] = 1
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'version 2'): read_transform_presets(path)

    def test_presets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'presets.json'
            for axes, version in ((VIEW_AXES, 1), (OBJECT_AXES, 2)):
                preset = make_preset(STEP, (step(ROTATE, axes),))
                write_transform_presets({'Turn': preset}, path)
                self.assertEqual(json.loads(path.read_text())['version'], version)
                self.assertEqual(read_transform_presets(path)['Turn'].transforms[0].axes, axes)


if __name__ == '__main__': unittest.main()
