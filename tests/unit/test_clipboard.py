"""Composer clipboard round trips, placement and hostile input checks."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from phosphor.engine import clipboard as cb
from phosphor.engine.composition import (
    Project, Note, Clip, empty_settings, validate_project, MAX_BEATS,
)


class ClipboardTests(unittest.TestCase):
    def test_beam_spaces(self):
        for space, points in (
                ('beam:intensity', ((2., .1, 'curve', 1., 64.), (4., 64., 'hold'))),
                ('beam:decay_time', ((2., .001, 'curve', .01, 5.), (4., 5., 'linear'))),
                ('beam-color', ((2., '#12abef', 'curve', .2, .8), (4., '#ff0000', 'hold')))):
            with self.subTest(space=space):
                payload = self.roundtrip(cb.copy_nodes(points, (0, 1), space))
                self.assertEqual(payload['space'], space)
                self.assertEqual(payload['nodes'][0][0], 0.)
                pasted, picked = cb.paste_beam_nodes((), payload, 6., 16., space)
                self.assertEqual(pasted, tuple((p[0] + 4., *p[1:]) for p in points))
                self.assertEqual(picked, (0, 1))
                with self.assertRaises(ValueError): cb.paste_beam_nodes((), payload, 0., 16., 'gain')
                with self.assertRaises(ValueError): cb.paste_audio_nodes((), payload, 0., 16.)

    def test_invalid_beam_values_and_handles(self):
        for space, point in (
                ('beam:intensity', (0., .01, 'linear')),
                ('beam:intensity', (0., 65., 'linear')),
                ('beam:intensity', (0., 1., 'curve', .01, 2.)),
                ('beam:decay_time', (0., 0., 'hold')),
                ('beam:decay_time', (0., 6., 'linear')),
                ('beam:decay_time', (0., .2, 'curve', .1, 6.)),
                ('beam-color', (0., '#nope', 'linear')),
                ('beam-color', (0., '#123456', 'curve', -.1, .8))):
            with self.subTest(space=space, point=point), self.assertRaises(ValueError):
                cb.copy_nodes((point,), (0,), space)

    def test_beam_paste_rejects_other_scalar_and_keeps_jump_pairs(self):
        points = ((0., 1., 'linear'), (2., 2., 'hold'), (2., 3., 'linear'))
        payload = cb.copy_nodes(points, (0, 1, 2), 'beam:intensity')
        with self.assertRaises(ValueError): cb.paste_beam_nodes((), payload, 0., 16., 'beam:decay_time')
        pasted, picked = cb.paste_beam_nodes(((0., 4., 'linear'), (8., 5., 'linear')), payload, 4., 16., 'beam:intensity')
        self.assertEqual(pasted[1:4], ((4., 1., 'linear'), (6., 2., 'hold'), (6., 3., 'linear')))
        self.assertEqual(picked, (1, 2, 3))

    def roundtrip(self, payload):
        result = cb.from_text(cb.to_text(payload))
        self.assertEqual(result, payload)
        return result

    def test_notes(self):
        project = Project(notes=(Note(8, 2, 64), Note(4, 1, 62), Note(4, 3, 60)))
        payload = self.roundtrip(cb.copy_notes(project, (0, 1, 2)))
        self.assertEqual([n[0] for n in payload['notes']], [0, 0, 4])
        self.assertEqual([n[2] for n in payload['notes']], [60, 62, 64])
        result, indices = cb.paste_notes(project, payload, 20)
        self.assertEqual(indices, (3, 4, 5))
        self.assertEqual([result.notes[i].start for i in indices], [20, 20, 24])
        self.assertEqual(validate_project(result), result)
        result, indices = cb.paste_notes(Project(), payload, MAX_BEATS)
        self.assertTrue(all(result.notes[i].end <= MAX_BEATS for i in indices))
        validate_project(result)
        self.assertEqual(cb.describe(payload), '3 notes')

    def test_clips(self):
        settings = replace(empty_settings(), drawing_gain=.42)
        lane = (('music_gain', ((0., .5, 'hold'), (2., 1., 'linear'))),)
        source = Project(clips=(Clip(3, 4, settings, 'mixed', 'First', False, lane),
                                Clip(9, 2, settings, name='Second')))
        payload = self.roundtrip(cb.copy_clips(source, (1, 0)))
        self.assertEqual([c['offset'] for c in payload['clips']], [0, 6])
        self.assertIsInstance(payload['clips'][0]['scene'], dict)
        result, indices = cb.paste_clips(Project(), payload, 20)
        self.assertEqual(indices, (0, 1))
        self.assertEqual([c.start for c in result.clips], [20, 26])
        self.assertEqual(result.clips[0].settings, settings)
        self.assertEqual(result.clips[0].lanes, lane)
        self.assertFalse(result.clips[0].local_time)
        validate_project(result)
        one = cb.copy_clips(source, (0,))
        target = Project(clips=(Clip(0, 4, settings), Clip(6, 4, settings)))
        for beat, expected in ((5, (5, 1)), (2, (4, 2))):
            result, indices = cb.paste_clips(target, one, beat)
            pasted = result.clips[indices[0]]
            self.assertEqual((pasted.start, pasted.length), expected)
            validate_project(result)
        with self.assertRaisesRegex(ValueError, 'There is no room for the clips there.'):
            cb.paste_clips(target, one, MAX_BEATS)
        self.assertEqual(cb.describe(one), '1 clip')

    def test_nodes(self):
        points = ((2., .5, 'linear'), (4., 1., 'hold'), (7., -.5, 'linear'))
        payload = self.roundtrip(cb.copy_nodes(points, (2, 0, 1)))
        self.assertEqual([p[0] for p in payload['nodes']], [0, 2, 5])
        existing = ((0., 1., 'hold'), (9., 1., 'hold'), (11., 1., 'hold'), (18., 1., 'hold'))
        result, indices = cb.paste_nodes(existing, payload, 8, 12)
        self.assertEqual([p[0] for p in result], [0, 8, 10, 11, 18])
        self.assertEqual(indices, (1, 2))
        result, indices = cb.paste_nodes(existing, payload, 8, 20)
        self.assertEqual([p[0] for p in result], [0, 8, 10, 13, 18])
        self.assertEqual(indices, (1, 2, 3))
        self.assertEqual(cb.describe(payload), '3 automation nodes')
        with self.assertRaises(ValueError):
            cb.paste_nodes(points, payload, 30, 20)

    def test_audio_spaces(self):
        points = ((2., .5, 'linear'), (4., 1., 'hold'), (7., .2, 'linear'))
        spaces = ('clip-gain', 'pan', 'phase', 'delay', *(f'effect:{kind}.{field.name}'
                  for kind, spec in cb.EFFECTS.items() for field in spec.fields if field.low is not None))
        for space in spaces:
            with self.subTest(space=space):
                payload = self.roundtrip(cb.copy_nodes(points, (0, 1, 2), space))
                self.assertEqual(payload['space'], space)
                self.assertEqual(cb.describe(payload), '3 automation nodes')
        payload = self.roundtrip(cb.copy_nodes(points, (0, 1, 2)))
        self.assertNotIn('space', payload)
        cb.paste_nodes((), payload, 0., 10.)
        for bad in (dict(payload, space='bad'), dict(payload, space='effect:bad.field'),
                    dict(payload, space='pan', nodes=[[0., 1.1, 'linear']]),
                    dict(payload, space='pan', nodes=[[0., -.1, 'hold']]),
                    dict(payload, space='pan', nodes=[[0., .5, 'curve', .1, 1.2]])):
            with self.subTest(bad=bad), self.assertRaises(ValueError): cb.from_text(json.dumps(bad))

    def test_paste_audio_nodes(self):
        payload = cb.copy_nodes(((2., .5, 'linear'), (4., 1., 'hold'), (7., .2, 'linear')), (0, 1, 2), 'pan')
        points = ((0., 1., 'hold'), (9., 1., 'hold'), (11., 1., 'hold'), (18., 1., 'hold'))
        result, indices = cb.paste_audio_nodes(points, payload, 8., 12.)
        self.assertEqual([p[0] for p in result], [0., 8., 10., 11., 18.])
        self.assertEqual(indices, (1, 2))
        result, indices = cb.paste_audio_nodes(points, payload, 8., 20.)
        self.assertEqual([p[0] for p in result], [0., 8., 10., 13., 18.])
        self.assertEqual(indices, (1, 2, 3))
        with self.assertRaisesRegex(ValueError, 'no room'): cb.paste_audio_nodes(points, payload, 21., 20.)

    def test_audio_curve_handles(self):
        points = ((2., .5, 'curve', .1, .9), (4., 1., 'hold'))
        for space in ('clip-gain', 'pan', 'phase', 'delay', 'effect:filter.cutoff'):
            if space.startswith('effect:'):
                kind, spec = next(iter(cb.EFFECTS.items()))
                field = next(f for f in spec.fields if f.low is not None)
                space = f'effect:{kind}.{field.name}'
            payload = self.roundtrip(cb.copy_nodes(points, (0, 1), space))
            pasted, _ = cb.paste_audio_nodes((), payload, 3., 10.)
            self.assertEqual(pasted, ((3., .5, 'curve', .1, .9), (5., 1., 'hold')))

    def test_bad_documents(self):
        note = cb.copy_notes(Project(notes=(Note(0, 1, 60),)), (0,))
        clip = cb.copy_clips(Project(clips=(Clip(0, 4, empty_settings()),)), (0,))
        node = cb.copy_nodes(((0., 1., 'linear'), (2., 0., 'hold')), (0, 1))
        bad = [None, '', '{', '[]', '{"x": NaN}',
               '{"format":1,"format":2}', json.dumps(dict(note, extra=1)),
               json.dumps(dict(note, format='wrong')), json.dumps(dict(note, version=True)),
               json.dumps(dict(note, kind='unknown')), json.dumps(dict(note, notes=[])),
               json.dumps(dict(note, notes=[[True, 1, 60, .5]])),
               json.dumps(dict(note, notes=[[0, 0, 60, .5]])),
               json.dumps(dict(note, notes=[[0, 1, 109, .5]])),
               json.dumps(dict(note, notes=[[0, 1, 60.0, .5]])),
               json.dumps(dict(note, notes=[[0, 1, 60, 2]])),
               json.dumps(dict(note, notes=[[MAX_BEATS, 1, 60, .5]])),
               json.dumps(dict(note, notes=note['notes'] * (cb.MAX_NOTES + 1))),
               json.dumps(dict(node, nodes=list(reversed(node['nodes'])))),
               json.dumps(dict(node, nodes=[[0, 1, 'bad']])),
               json.dumps(dict(node, nodes=[[0, True, 'hold']])),
               json.dumps(dict(node, nodes=[[0, 1, 'hold'], [0, 0, 'hold'], [0, .5, 'hold']])),
               json.dumps(dict(node, nodes=[[1, 1, 'hold']]))]
        for field, value in [('mode', 'bad'), ('name', 'x' * 65), ('local_time', 1),
                             ('offset', -1), ('length', False), ('extra', 1),
                             ('lanes', {'unknown': [[0, 1, 'hold']]}),
                             ('lanes', {'music_gain': []})]:
            item = deepcopy(clip)
            item['clips'][0][field] = value
            bad.append(json.dumps(item))
        item = deepcopy(clip)
        item['clips'][0]['scene']['version'] = -1
        bad.append(json.dumps(item))
        item = deepcopy(clip)
        item['clips'][0]['scene']['settings']['extra'] = 1
        bad.append(json.dumps(item))
        for text in bad:
            with self.subTest(text=str(text)[:120]), self.assertRaises(ValueError):
                cb.from_text(text)
        with patch.object(cb, 'MAX_TEXT', 10), self.assertRaises(ValueError):
            cb.from_text(json.dumps(note))

    def test_switch_nodes(self):
        points = ((2., 0., 'hold'), (4., 1., 'hold'), (7., 1., 'hold'))
        payload = self.roundtrip(cb.copy_nodes(points, (0, 1, 2), 'switch'))
        self.assertEqual(payload['nodes'], [[0., 0., 'hold'], [2., 1., 'hold'], [5., 1., 'hold']])
        for nodes in ([[0., .5, 'hold']], [[0., 1., 'linear']], [[0., True, 'hold']],
                      [[0., 1., 'hold'], [0., 0., 'hold']], [[0., 1., 'hold'], [2., 0., 'hold'], [1., 1., 'hold']]):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                cb.from_text(json.dumps(dict(payload, nodes=nodes)))
        existing = ((0., 1., 'hold'), (9., 0., 'hold'), (12., 1., 'hold'))
        self.assertEqual(cb.paste_switch_nodes(existing, payload, 8., 20.),
                         ((0., 1., 'hold'), (8., 0., 'hold'), (10., 1., 'hold')))
        self.assertEqual(cb.paste_switch_nodes((), payload, 8., 9.),
                         ((0., 1., 'hold'), (8., 0., 'hold'), (9., 1., 'hold')))
        for paste in (cb.paste_nodes, cb.paste_audio_nodes):
            with self.assertRaises(ValueError): paste((), payload, 0., 20.)
        with self.assertRaises(ValueError): cb.paste_switch_nodes((), dict(payload, space='gain'), 0., 20.)
        with self.assertRaises(ValueError): cb.paste_switch_nodes((), payload, 20., 20.)

    def test_selection_and_capacity(self):
        project = Project(notes=(Note(0, 1, 60),), clips=(Clip(0, 4, empty_settings()),))
        for indices in ((), (-1,), (1,), (True,), ('0',), None):
            for copy in (cb.copy_notes, cb.copy_clips):
                with self.subTest(copy=copy, indices=indices), self.assertRaises(ValueError):
                    copy(project, indices)
        payload = cb.copy_notes(project, (0,))
        with patch.object(cb, 'MAX_NOTES', 1), self.assertRaises(ValueError):
            cb.paste_notes(project, payload, 4)
        payload = cb.copy_clips(project, (0,))
        with patch.object(cb, 'MAX_CLIPS', 1), self.assertRaises(ValueError):
            cb.paste_clips(project, payload, 4)
        points = tuple((float(i), 1., 'hold') for i in range(cb.MAX_POINTS))
        payload = cb.copy_nodes(points, (0,))
        with self.assertRaises(ValueError):
            cb.paste_nodes(points, payload, 300, 400)


if __name__ == '__main__':
    unittest.main()
