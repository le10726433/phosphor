"""Captured tracer targets stay safe across scene edits; no GUI or OpenCV import needed."""
import builtins
import importlib
import sys
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

from phosphor.editor.video_tracer import TracerTarget, find_target, find_project_target


@dataclass(frozen=True)
class Trace:
    key: str


class VideoTracerStateTests(unittest.TestCase):
    def setUp(self):
        self.trace = Trace('one')
        self.shapes = [SimpleNamespace(trace=None), SimpleNamespace(trace=self.trace, solid='Video trace')]

    def test_add(self):
        self.assertEqual(find_target(TracerTarget('add', 12), 12, []), ())
        self.assertIsNone(find_target(TracerTarget('add', 12), 13, self.shapes))

    def test_update_follows_identity_after_reorder(self):
        target = TracerTarget('update', 12, self.trace)
        self.assertEqual(find_target(target, 12, self.shapes), 1)
        self.assertEqual(find_target(target, 12, self.shapes[::-1]), 0)

    def test_identity_preferred_over_equality(self):
        equal = SimpleNamespace(trace=Trace('one'), solid='Video trace')
        target = TracerTarget('update', 12, self.trace)
        self.assertEqual(find_target(target, 12, [equal, self.shapes[1]]), 1)
        self.assertEqual(find_target(target, 12, [equal]), 0)

    def test_update_gone(self):
        target = TracerTarget('update', 12, self.trace)
        self.assertIsNone(find_target(target, 13, self.shapes))
        self.assertIsNone(find_target(target, 12, []))
        self.assertIsNone(find_target(target, 12, [SimpleNamespace(trace=Trace('other'))]))
        self.assertIsNone(find_target(TracerTarget('update', 12), 12, self.shapes))

    def test_replace(self):
        target = TracerTarget('replace', 12, rows=(0, 1), shapes=tuple(self.shapes))
        self.assertEqual(find_target(target, 12, self.shapes), (0, 1))
        self.assertIsNone(find_target(target, 13, self.shapes))
        self.assertIsNone(find_target(target, 12, self.shapes[:1]))
        self.assertIsNone(find_target(target, 12, self.shapes[::-1]))
        self.assertIsNone(find_target(target, 12, [SimpleNamespace(trace=None), self.shapes[1]]))

    def test_invalid_replace(self):
        for rows, shapes in (((), ()), ((-1,), (self.shapes[0],)), ((0, 1), (self.shapes[0],))):
            self.assertIsNone(find_target(TracerTarget('replace', 12, rows=rows, shapes=shapes), 12, self.shapes))

    def test_workspace_clip_and_parked_trace(self):
        target = TracerTarget('update', 'Composer', self.trace, clip_index=2)
        self.assertEqual(find_target(target, 'Composer', self.shapes, 2), 1)
        self.assertIsNone(find_target(target, 'Composer', self.shapes, 1))
        self.assertIsNone(find_target(target, 'Sandbox', self.shapes, 2))
        self.assertIsNone(find_target(target, 'Composer', [SimpleNamespace(solid='Cube', trace=self.trace)], 2))
        self.assertEqual(find_target(TracerTarget('add', 'Composer', clip_index=2), 'Composer', [], 2), ())
        self.assertIsNone(find_target(TracerTarget('add', 'Composer', clip_index=2), 'Composer', [], 1))

    def test_state_import_with_qt_and_cv_blocked(self):
        original = builtins.__import__
        def blocked(name, *args, **kwargs):
            if name.split('.')[0] in ('PySide6', 'cv2'):
                raise ImportError('Qt and OpenCV blocked by state test')
            return original(name, *args, **kwargs)
        name = 'phosphor.editor.video_tracer'
        spec = importlib.util.find_spec(name)
        module = importlib.util.module_from_spec(spec)
        with patch.object(builtins, '__import__', blocked), patch.dict(sys.modules, {name: module}):
            spec.loader.exec_module(module)
            self.assertEqual(module.find_target(module.TracerTarget('add', 1), 1, []), ())

    def test_update_across_clips_prefers_identity(self):
        target = TracerTarget('update', 'Composer', self.trace, clip_index=0)
        equal = SimpleNamespace(solid='Video trace', trace=Trace('one'))
        clips = [SimpleNamespace(settings=SimpleNamespace(shapes=[equal])),
                 SimpleNamespace(settings=SimpleNamespace(shapes=self.shapes))]
        self.assertEqual(find_project_target(target, clips, 0, [equal]), (1, 1))
        self.assertEqual(find_project_target(target, clips[:1], 0, [equal]), (0, 0))
        self.assertIsNone(find_project_target(target, clips[:1], 0,
            [SimpleNamespace(solid='Cube', trace=self.trace)]))

    def test_add_and_replace_refuse_removed_clip(self):
        for target in (TracerTarget('add', 'Composer', clip_index=2),
                       TracerTarget('replace', 'Composer', rows=(0,),
                                    shapes=(self.shapes[0],), clip_index=2)):
            self.assertIsNone(find_target(target, 'Composer', self.shapes, 2, clip_count=2))
        self.assertEqual(find_target(TracerTarget('add', 'Composer', clip_index=1),
                                    'Composer', [], 1, clip_count=2), ())


if __name__ == '__main__':
    unittest.main()
