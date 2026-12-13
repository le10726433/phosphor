"""The scalar roll coordinates keep absolute values and cubic handles reversible."""
import math
import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
import numpy as np
from phosphor.engine import audio_edit, automation
from phosphor.engine import beam_lanes as beam


class Point:
    def __init__(self, x, y): self._x, self._y = x, y
    def x(self): return self._x
    def y(self): return self._y


def roll_methods():
    # Exercise the editor's geometry and guards without starting Qt.
    path = Path(__file__).resolve().parents[2] / 'phosphor/editor/composer_view.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = {'block_offsets', 'segment_polyline', 'segment_at', 'add_node_on_line',
             'audio_handle_move', 'audio_segment_move', 'track_lane_move', 'gain_lane_move'}
    methods = [n for c in tree.body if isinstance(c, ast.ClassDef) and c.name == 'TimelineView'
               for n in c.body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = dict(np=np, automation=automation, audio_edit=audio_edit, beam_lanes=beam,
                     QPointF=Point, SEGMENT_PIXELS=5, COLLAPSED_HEIGHT=20,
                     is_beam=lambda key: key is not None and key[0] == 'beam',
                     is_color=lambda key: False, replace=replace)
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), 'exec'), namespace)
    return type('Roll', (), {name: namespace[name] for name in names})


class BeamRollTests(unittest.TestCase):
    def test_empty_dialog_fields_return_none(self):
        path = Path(__file__).resolve().parents[2] / 'phosphor/editor/beam_function_dialog.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for c in tree.body if isinstance(c, ast.ClassDef)
                      for n in c.body if isinstance(n, ast.FunctionDef) and n.name == 'function')
        namespace = dict(beam_lanes=beam)
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
        for name, fields in (('intensity', ('Expression',)), ('flash_color', ('L', 'C', 'h'))):
            dialog = SimpleNamespace(name=name, fields={k: SimpleNamespace(text=lambda: '  ') for k in fields})
            self.assertIsNone(namespace['function'](dialog))

    def test_scalar_geometry_hit_and_split_use_absolute_units_without_clip(self):
        for shape in ('linear', 'curve'):
            view = roll_methods()(); key = ('beam', 'intensity')
            absolute = ((0., .1, shape, 64., .1) if shape == 'curve' else (0., .1, shape),
                        (4., 64., 'linear'))
            view.lane = beam.BeamLane(absolute)
            points = tuple((p[0], beam.to_roll(key[1], p[1]), p[2],
                            *(beam.to_roll(key[1], h) for h in p[3:])) for p in absolute)
            view.beam_lane = lambda key: view.lane
            view.node_lane_points = lambda key: points
            view.node_points = lambda rect, points, key: [Point(p[0], 100*p[1]) for p in points]
            view.gain_y = lambda rect, value: 100*value
            expected = automation.gain_at(absolute, (1., 0.), 2.)
            line = view.segment_polyline(None, points, 0, key=key)
            self.assertAlmostEqual(line[24].y(), 100*beam.to_roll(key[1], expected))
            self.assertEqual(view.segment_at(None, points, 2., line[24].y(), key), 0)
            self.assertIsNone(view.segment_at(None, points, 2., 0., key))
            view.clip = None
            view.beats_at = view.snapped = lambda value, **kw: value
            view.lane_origin = lambda key: 0.
            view.lane_length = lambda key: 4.
            view.set_beam_lane = lambda key, lane: setattr(view, 'lane', lane)
            view.add_node_on_line(key, points, 0, None, 2.)
            self.assertAlmostEqual(view.lane.points[1][1], expected)
            for t in np.linspace(0., 4., 51):
                self.assertAlmostEqual(automation.gain_at(view.lane.points, (1., 0.), t),
                                       automation.gain_at(absolute, (1., 0.), t))

    def test_block_layout_tracks_beam_appearance_and_removal(self):
        view = roll_methods()()
        view.block, view.collapsed_blocks, view._block_layout = 100, set(), (None, ())
        view.clip = SimpleNamespace(settings=SimpleNamespace(colour=()))  # The same clip throughout.
        view.project = SimpleNamespace(beam=())
        view.shown = [SimpleNamespace(key=('object', 0))]
        view.lane_blocks = lambda: view.shown
        self.assertEqual(len(view.block_offsets()), 1)
        view.shown.insert(0, SimpleNamespace(key=('beam',))); view.project = SimpleNamespace(beam=(('intensity', None),))
        self.assertEqual(view.block_offsets(), ((0, 100), (100, 100)))
        view.shown.pop(0); view.project = SimpleNamespace(beam=())
        self.assertEqual(view.block_offsets(), ((0, 100),))

    def test_audio_movers_ignore_unavailable_lanes(self):
        view = roll_methods()(); view.node_lane_points = lambda key: None
        for name, drag in (
                ('audio_handle_move', ('audio-handle', ('track-lane', 0, 'pan'), (), 0, 1, 0)),
                ('audio_segment_move', ('audio-bend', ('track-lane', 0, 'pan'), (), 0, 0, 0, False, None)),
                ('track_lane_move', ('track-lane', 0, 0, 0, 0, False, 'pan', None, None, (0, 0))),
                ('gain_lane_move', ('audio-gain', 0, 0, 0, 0, False, None, (0, 0)))):
            view.drag = drag
            getattr(view, name)(None, 0, 0)

    def test_log_roundtrip(self):
        for name, (low, high) in beam.SCALAR_RANGES.items():
            for i in range(101):
                g = -1 + i / 50
                value = low * (high / low) ** (i / 100)
                with self.subTest(name=name, g=g):
                    self.assertAlmostEqual(beam.to_roll(name, value), g)
                    self.assertAlmostEqual(beam.from_roll(name, g), value)
                    self.assertAlmostEqual(beam.to_roll(name, beam.from_roll(name, g)), g)
            self.assertAlmostEqual(beam.to_roll(name, math.sqrt(low * high)), 0.)

    def test_handles_roundtrip_and_clamps(self):
        for name, (low, high) in beam.SCALAR_RANGES.items():
            point = (4., math.sqrt(low*high), 'curve', low, high)
            roll = (point[0], beam.to_roll(name, point[1]), point[2], *(beam.to_roll(name, h) for h in point[3:]))
            restored = (roll[0], beam.from_roll(name, roll[1]), roll[2], *(beam.from_roll(name, h) for h in roll[3:]))
            self.assertEqual(restored[:1] + restored[2:3], point[:1] + point[2:3])
            for a, b in zip((restored[1], *restored[3:]), (point[1], *point[3:])): self.assertAlmostEqual(a, b)
            self.assertEqual(beam.from_roll(name, -2), low)
            self.assertEqual(beam.from_roll(name, 2), high)
            self.assertEqual(beam.to_roll(name, low/2), -1.)
            self.assertEqual(beam.to_roll(name, high*2), 1.)
