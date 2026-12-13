"""Beam evaluation, clock ownership and backwards-compatible document gates (no Qt)."""
from tests.unit.scene_versions import downgrade, downgrade_project
from dataclasses import dataclass, replace, FrozenInstanceError
import unittest
from unittest.mock import patch

import numpy as np

from phosphor.engine import beam_lanes as b, signal_engine as se
from phosphor.engine.composition import Project, Clip, validate_project, render_song
from phosphor.engine.audio_clips import AudioTrack, AudioClip
from phosphor.engine.transforms import Param
from phosphor.engine.composition import clip_settings
from phosphor.editor import history
from phosphor.engine.track_effects import new_effect, with_lane, EFFECTS
from phosphor.storage import project_files as pf, app_files as af
from phosphor.display.glow_trail import VISUAL_RANGES
from phosphor.display.phosphor import PROFILE_RANGES

PREFS = dict(beam_intensity=5., afterglow_time=.05, flash_color='#ff8800', afterglow_color='#00ff00')


def beam(**lanes):
    return tuple(sorted(lanes.items()))


def colour(**values):
    return tuple(b.SceneColourRow(name, True, (Param(values[name]),))
                 for name in b.COLOUR_ROWS if name in values)


@dataclass(frozen=True)
class TrackClip(Clip):
    # The current Composer has one scene track; exercise the precedence contract for several.
    track: int = 0


class BeamTests(unittest.TestCase):
    def test_colour_edit_reuses_automated_geometry_baking_and_plan(self):
        from phosphor.engine import composition as c
        from phosphor.engine.transforms import new_transform
        points = ((0., 1., 'linear'), (4., .5, 'hold'))
        shape = se.Shape(lanes=(('shape_size', points),))
        step = new_transform('Scale')
        step = step.with_param('x', replace(step.param('x'), points=points))
        settings = se.Settings(shapes=(shape,), scene_stack=(step,))
        clip = Clip(0., 4., settings)
        project = Project(clips=(clip,))
        other = replace(project, clips=(replace(clip, settings=replace(settings, colour=colour(intensity=2.))),))
        ts = np.arange(64)/48000.
        c._baked_settings.cache_clear()
        c._baked_geometry.cache_clear()
        se.scene_plan.cache_clear()
        with patch.object(c, 'replace', wraps=replace) as baking:
            first = render_song(ts, project, settings)
            counts = (se.scene_plan.cache_info().misses,
                      sum(isinstance(call.args[0], se.Shape) for call in baking.call_args_list),
                      sum(isinstance(call.args[0], type(step)) for call in baking.call_args_list))
            second = render_song(ts, other, settings)
            after = (se.scene_plan.cache_info().misses,
                     sum(isinstance(call.args[0], se.Shape) for call in baking.call_args_list),
                     sum(isinstance(call.args[0], type(step)) for call in baking.call_args_list))
        np.testing.assert_array_equal(first, second)
        self.assertGreater(counts[0], 0)
        self.assertEqual(counts[1:], (1, 1))
        self.assertEqual(after, counts, 'plan misses, shape bakes, scene step bakes')

    def test_empty_functions_are_inactive_and_refused_in_documents(self):
        for name, function in (('intensity', ''), ('intensity', '  '),
                               ('flash_color', {'L': ''}), ('flash_color', {'L': '', 'C': '', 'h': ''})):
            lane = b.BeamLane(function=function)
            self.assertFalse(b.active(lane))
            self.assertEqual(b.set_lane((), name, lane), ())
            with self.assertRaises(ValueError): b.validate_beam(((name, lane),))
            with self.assertRaises(ValueError): b.read_beam({name: {'function': function}})

    def test_colour_math(self):
        for color in ('#ff0000', '#00ff00', '#000000', '#ffffff', '#123abc'):
            self.assertEqual(b.blend(color, '#00ff00', 0.), color)
            self.assertEqual(b.blend('#ff0000', color, 1.), color)
            rgb = b.hex_to_srgb(color)
            np.testing.assert_allclose(b.oklab_to_srgb(b.srgb_to_oklab(rgb)), rgb, atol=1e-6)
        midpoint = b.blend('#ff0000', '#00ff00', .5)
        self.assertNotEqual(midpoint, '#808000')
        self.assertGreater(b.hex_to_srgb(midpoint)[0], .6)
        np.testing.assert_allclose(b.srgb_to_linear(b.linear_to_srgb([0., .1, 1.])), [0., .1, 1.], atol=1e-14)
        lab = b.srgb_to_oklab([.8, .2, .1])
        np.testing.assert_allclose(b.oklch_to_oklab(b.oklab_to_oklch(lab)), lab, atol=1e-14)
        rgb = b.oklch_to_srgb([[1., 4., -900.], [-1., .4, 120.], [.5, 3., 800.]])
        self.assertTrue(np.all(np.isfinite(rgb) & (rgb >= 0.) & (rgb <= 1.)))

    def test_scalar_clamps_and_fallbacks(self):
        self.assertEqual(b.SCALAR_RANGES['intensity'], VISUAL_RANGES['beam_intensity'])
        self.assertEqual(b.SCALAR_RANGES['decay_time'], PROFILE_RANGES['afterglow_time'])
        for name, limits in b.SCALAR_RANGES.items():
            low, high = limits
            for text, expected in (('0', low), ('-1e9', low), ('1e9', high), ('sqrt(-1)', 2.), ('1/0', 2.)):
                lane = replace(b.one_node(2.), function=text)
                self.assertEqual(b.scalar_value(lane, 0., 0., 3., name), expected)
            lane = b.BeamLane(((0., float('nan'), 'hold'),), 'sqrt(-1)')
            self.assertEqual(b.scalar_value(lane, 0., 0., 3., name), 3.)
            value = b.scalar_value(b.BeamLane(function='sqrt(-1)'), [0., 1.], [0., 1.], float('nan'), name)
            np.testing.assert_array_equal(value, [low, low])

    def test_functions_read_nodes(self):
        points = ((0., 1., 'linear'), (2., 3., 'hold'))
        lane = b.BeamLane(points, ' v + 0*t ')
        np.testing.assert_allclose(b.scalar_value(lane, [0., 1., 2.], [0., .5, 1.], 5.), [1., 2., 3.])
        lane = b.BeamLane(((0., '#ff8800', 'linear'),), {'L': 'l', 'C': 'c', 'h': 'h'})
        self.assertEqual(b.color_value(lane, 0., 0., '#ffffff'), '#ff8800')
        self.assertEqual(b.color_value(replace(lane, function={'h': 'h + 720'}), 0., 0., '#ffffff'), '#ff8800')
        nan = replace(lane, function={'L': 'sqrt(-1)', 'C': 'sqrt(-1)', 'h': 'sqrt(-1)'})
        self.assertEqual(b.color_value(nan, 0., 0., '#ffffff'), '#ff8800')
        self.assertEqual(b.color_value(b.BeamLane(function={'h': 'sqrt(-1)'}), 0., 0., '#123abc'), '#123abc')
        rotating = replace(lane, function={'h': 'h + 90*p'})
        colors = b.color_value(rotating, [0., 1.], [0., .5], '#ffffff')
        self.assertNotEqual(colors[0], colors[1])
        self.assertEqual(rotating.points, lane.points)
        extreme = b.color_value(replace(lane, function={'L': '1e6', 'C': '1e6', 'h': '-1e6'}), 0., 0., '#ffffff')
        rgb = b.hex_to_srgb(extreme)
        self.assertTrue(np.all((rgb >= 0.) & (rgb <= 1.)))

    def test_whitelist_and_validation(self):
        for expression in ('__import__(1)', 'open(1)', 'v.real', 'np.sin(p)', 'unknown', 'v + 0*s'):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                b.validate_beam(beam(intensity=b.BeamLane(function=expression)))
        for lane in (b.BeamLane(((0., 0., 'linear'),)), b.BeamLane(((0., float('nan'), 'hold'),)),
                     b.BeamLane(((0., 1., 'curve', .1),)), b.BeamLane(((0., 1., 'curve', 0., 2.),)),
                     b.BeamLane(((2., 1., 'hold'), (1., 1., 'hold'))),
                     b.BeamLane(((0., 1., 'hold'),)*3), b.BeamLane(((0., 1., 'hold'),)*257),
                     b.BeamLane(function='open(t)')):
            with self.subTest(lane=lane), self.assertRaises(ValueError): b.validate_beam(beam(intensity=lane))
        for lanes in ((('bad', b.one_node(1.)),), (('intensity', b.BeamLane()),),
                      (('intensity', b.one_node(1.)),)*2,
                      (('intensity', b.one_node(1.)), ('decay_time', b.one_node(1.)))):
            with self.assertRaises(ValueError): b.validate_beam(lanes)
        for lane in (b.one_node('#bad'), b.BeamLane(((0., '#000000', 'curve', -.1, 1.),)),
                     b.BeamLane(function={'x': 'p'}), b.BeamLane(function={'L': 1})):
            with self.assertRaises(ValueError): b.validate_beam(beam(flash_color=lane))
        b.validate_beam(beam(intensity=b.BeamLane(((0., 1., 'hold'), (0., 2., 'curve', 3., 4.)))))
        source = {'h': 'h+90*p'}
        lane = b.BeamLane(function=source); source['h'] = '0'
        self.assertEqual(lane.function['h'], 'h+90*p')
        with self.assertRaises(TypeError): lane.function['h'] = '0'
        with self.assertRaises(FrozenInstanceError): lane.points = ()

    def test_node_interpolation_and_editor_helpers(self):
        lane = b.BeamLane(((0., '#ff0000', 'curve', 0., 0.), (2., '#00ff00', 'hold')))
        self.assertEqual(b.color_value(lane, 1., 0., '#ffffff'), b.blend('#ff0000', '#00ff00', .125))
        self.assertEqual(b.color_value(replace(lane, points=((0., '#ff0000', 'hold'), lane.points[1])), 1., 0., '#ffffff'), '#ff0000')
        original = b.set_lane((), 'intensity', b.one_node(2.))
        modified = b.with_function(original, 'intensity', ' v * 2 ')
        self.assertIsNone(original[0][1].function)
        self.assertEqual(modified[0][1].function, ' v * 2 ')
        self.assertEqual(b.set_lane(modified, 'intensity', b.BeamLane()), ())
        self.assertEqual(b.with_function((), 'intensity', ''), ())
        b.validate_beam(b.with_function(original, 'intensity', ''))
        with self.assertRaises(ValueError): b.set_lane((), 'bad', b.one_node(1.))

    def test_precedence_per_parameter(self):
        first = se.Settings(colour=colour(intensity=2.))
        second = se.Settings(colour=colour(intensity=3., decay_time=.2))
        # Deliberately list the higher track first: track numbers define priority.
        project = Project(clips=(TrackClip(2., 4., second, track=2), TrackClip(2., 4., first, track=1)),
                          beam=beam(flash_color=b.one_node('#ff0000')))
        values = b.resolve(project, 3., PREFS)
        self.assertEqual(values, dict(beam_intensity=(2., 'scene'), afterglow_time=(.2, 'scene'), flash_color=('#ff0000', 'project')))
        self.assertNotIn('afterglow_color', values)
        driven = replace(project, beam=b.set_lane(project.beam, 'intensity', b.one_node(4.)))
        self.assertEqual(b.resolve(driven, 3., PREFS)['beam_intensity'], (4., 'project'))
        self.assertEqual(b.resolve(project, 1., PREFS), {'flash_color': ('#ff0000', 'project')})
        self.assertEqual(b.resolve(project, 6., PREFS), {'flash_color': ('#ff0000', 'project')})
        muted = replace(project, clips=(project.clips[0], replace(project.clips[1], muted=True)))
        self.assertEqual(b.resolve(muted, 3., PREFS)['beam_intensity'], (3., 'scene'))
        self.assertEqual(b.resolve(Project(), 0., PREFS), {})
        off = replace(first, colour=(replace(first.colour[0], on=False),))
        self.assertEqual(b.resolve(replace(project, clips=(replace(project.clips[1], settings=off),)), 3., PREFS),
                         {'flash_color': ('#ff0000', 'project')})
        scene = se.Settings(colour=(b.SceneColourRow('flash_color', True, (Param(240.), Param(.3), Param(.5))),))
        self.assertEqual(b.resolve(replace(project, clips=(Clip(2., 4., scene),)), 3., PREFS)['flash_color'],
                         ('#ff0000', 'project'))

    def test_scene_and_project_clocks(self):
        settings = se.Settings(tempo=90., colour=(b.SceneColourRow('intensity', True, (Param(2., 't+p'),)),))
        self.assertEqual(b.resolve_scene(settings, 2., PREFS)['beam_intensity'], (5., 'scene'))
        for local in (True, False):
            clip = Clip(4., 8., settings, local_time=local, time_offset=1.)
            project = Project(clips=(clip,), tempo_changes=((4., 60.),))
            seconds = float(project.seconds(6.))
            scene_t = seconds - float(project.seconds(3. if local else 0.))
            origin = 3. if local else 0.
            self.assertEqual(b.resolve(project, 6., PREFS)['beam_intensity'], (scene_t+6.-origin, 'scene'))
        project = Project(beam=beam(intensity=b.BeamLane(function='t+p')), tempo_changes=((4., 60.),))
        self.assertEqual(b.resolve(project, 6., PREFS)['beam_intensity'], (10., 'project'))
        nested = dict(beam_intensity=5., phosphor_custom={k: v for k, v in PREFS.items() if k != 'beam_intensity'})
        self.assertEqual(b.resolve_scene(se.Settings(colour=colour(decay_time=.05)), 0., nested)['afterglow_time'], (.05, 'scene'))

    def test_beam_never_changes_audio_or_plan(self):
        settings = se.Settings(shapes=(se.Shape(),))
        changed = replace(settings, colour=(b.SceneColourRow('intensity', True, (Param(2., '2*t+1'),)),))
        se.validate(changed)
        ts = np.arange(64)/48000.
        for a, c in zip(se.render(ts, settings), se.render(ts, changed)): np.testing.assert_array_equal(a, c)
        before = se.scene_plan.cache_info().misses
        se.render(ts, changed)
        self.assertEqual(se.scene_plan.cache_info().misses, before)
        project = Project(clips=(Clip(0., 4., settings),))
        other = replace(project, clips=(replace(project.clips[0], settings=changed),))
        np.testing.assert_array_equal(render_song(ts, project, settings), render_song(ts, other, settings))

    def test_formats_and_legacy_versions(self):
        lanes = beam(intensity=b.BeamLane(((0., 2., 'curve', 3., 4.), (2., 5., 'linear')), ' v*(1 + sin(p)) '),
                     flash_color=b.BeamLane(((0., '#ff8800', 'linear'),), {'L': 'l', 'C': '', 'h': 'h + 90*p'}))
        settings = se.Settings(colour=(
            b.SceneColourRow('intensity', True, (Param(2., ' 2+t ', ((0., 1., 'curve', .1, .2), (2., .5, 'hold'))),)),
            b.SceneColourRow('flash_color', False, (Param(90., '90+p'), Param(.2), Param(.7)))))
        project = Project(beam=lanes, clips=(Clip(0., 4., settings),))
        validate_project(project)
        doc = pf.project_document(project)
        self.assertEqual(doc['version'], pf.PROJECT_VERSION)
        self.assertEqual(pf.project_from_document(doc), project)
        scene = af.scene_document(settings, 'drawing', '')
        self.assertEqual(scene['version'], af.SCENE_VERSION)
        self.assertEqual(af.scene_from_document(scene)[0], settings)
        self.assertNotEqual(af.scene_state(settings, 'drawing', ''), af.scene_state(se.Settings(), 'drawing', ''))
        self.assertEqual(doc['beam']['intensity']['function'], ' v*(1 + sin(p)) ')
        self.assertEqual(scene['colour']['intensity']['value']['expression'], ' 2+t ')
        self.assertFalse(scene['colour']['flash_color']['on'])
        with self.assertRaisesRegex(ValueError, 'require project version 13'):
            pf.project_from_document(dict(doc, version=12))
        with self.assertRaisesRegex(ValueError, f'requires scene version {af.SCENE_COLOUR_VERSION}'):
            af.scene_from_document(downgrade(scene, 33))
        with patch.object(pf, 'PROJECT_VERSION', 12), self.assertRaises(ValueError): pf.project_from_document(doc)
        with patch.object(af, 'SCENE_VERSION', 33), self.assertRaises(ValueError): af.scene_from_document(scene)
        legacy = pf.project_document(Project(clips=(Clip(0., 4., se.Settings()),)))
        legacy = downgrade_project(legacy, 33)
        legacy['version'] = 12
        self.assertNotIn('beam', legacy)
        self.assertEqual(pf.project_from_document(legacy), Project(clips=(Clip(0., 4., se.Settings()),)))
        empty_scene = af.scene_document(se.Settings(), 'drawing', '')
        self.assertNotIn('colour', empty_scene)
        self.assertEqual(af.scene_from_document(downgrade(empty_scene, 33))[0], se.Settings())
        for owner in (pf, af):
            with self.assertRaises(ValueError):
                (pf.project_from_document if owner is pf else af.scene_from_document)(dict(doc if owner is pf else scene, beam={'intensity': {'points': []}}))

    def test_scene_colour_evaluation(self):
        row = b.SceneColourRow('intensity', True, (Param(8.),))
        self.assertEqual(b.colour_value(row, 0., 0., PREFS), 8.)
        points = ((0., 1., 'linear'), (2., .5, 'hold'))
        varying = replace(row, params=(Param(8., 't+p', points, (.5, 1.)),))
        np.testing.assert_allclose(b.colour_value(varying, [1., 1.5, 2.], [2., 3., 4.], PREFS), [3., 3.375, 3.])
        unbaked = replace(row, params=(Param(8., points=((0., .5, 'hold'), (1., 1., 'hold'))),))
        np.testing.assert_array_equal(b.colour_value(unbaked, [0., 5.], [0., 10.], PREFS), [4., 4.])
        for expression in ('sqrt(-1)', '1/0', '10**400'):
            self.assertEqual(b.colour_value(replace(row, params=(Param(8., expression),)), 0., 0., PREFS), 8.)
            self.assertEqual(b.colour_value(replace(row, params=(Param(float('nan'), expression),)), 0., 0., PREFS), 5.)
        for name, (low, high) in b.SCALAR_RANGES.items():
            for text, expected in (('-100', low), ('1e9', high)):
                self.assertEqual(b.colour_value(b.SceneColourRow(name, True, (Param(low, text),)), 0., 0., PREFS), expected)
        color = b.SceneColourRow('flash_color', True, (Param(30., '30+360*p'), Param(.2), Param(.6)))
        colors = b.colour_value(color, [0., 1.], [0., 2.], PREFS)
        self.assertEqual(colors[0], colors[1])
        negative = replace(color, params=(Param(30., '-330'), Param(.2), Param(.6)))
        self.assertEqual(b.colour_value(negative, 0., 0., PREFS), colors[0])
        fallback = replace(color, params=tuple(Param(float('nan'), 'sqrt(-1)') for _ in range(3)))
        self.assertEqual(b.colour_value(fallback, 0., 0., PREFS), PREFS['flash_color'])
        zero = replace(color, params=(Param(0.), Param(.2, '-1'), Param(.6, '-1')))
        self.assertEqual(b.colour_value(zero, 0., 0., PREFS), '#000000')
        gain = ((0., -1., 'hold'),)
        negative_gain = replace(color, params=tuple(replace(p, expression='', points=gain) for p in color.params))
        with patch.object(b, 'colour_units_to_oklch', wraps=b.colour_units_to_oklch) as units:
            self.assertEqual(b.colour_value(negative_gain, 0., 0., PREFS), '#000000')
            np.testing.assert_array_equal(units.call_args.args[0], [330., 0., 0.])
        np.testing.assert_array_equal(b.colour_units_to_oklch(b.oklch_to_colour_units([.6, .2, 30.])), [.6, .2, 30.])

    def test_scene_colour_validation(self):
        row = b.SceneColourRow('intensity', False, (Param(2.),))
        b.validate_colour((row,))
        for text in ('s', 'x', 'y', 'z', 'unknown', 'v', 'l', 'c', 'h', 'obj'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                b.validate_colour((replace(row, params=(Param(2., text),)),))
        for rows in ([row], (row, row), (replace(row, name='bad'),),
                     (replace(row, params=()),), (replace(row, on=1),),
                     (b.SceneColourRow('decay_time', params=(Param(.2),)), row)):
            with self.subTest(rows=rows), self.assertRaises(ValueError): b.validate_colour(rows)
        for name in b.COLOUR_ROWS:
            fields = b.COLOUR_FIELDS[name]
            for i, field in enumerate(fields):
                low, high = b.SCALAR_RANGES[name] if field == 'value' else b.COLOUR_RANGES[field]
                params = [Param(b.SCALAR_RANGES[name][0] if f == 'value' else b.COLOUR_RANGES[f][0]) for f in fields]
                for value in (low-1., high+1., float('nan'), float('inf')):
                    bad = params.copy(); bad[i] = Param(value)
                    with self.assertRaises(ValueError): b.validate_colour((b.SceneColourRow(name, False, tuple(bad)),))
        with self.assertRaises(ValueError):
            b.validate_colour((replace(row, params=(Param(2., points=((0., 2., 'hold'),)),)),))
        with self.assertRaises(ValueError): se.validate(se.Settings(colour=(replace(row, params=(Param(-1.),)),)))

    def test_colour_baking_and_clip_local_gains(self):
        points = ((0., 1., 'linear'), (4., 0., 'hold'))
        row = b.SceneColourRow('intensity', True, (Param(8., points=points),))
        for local in (True, False):
            for changes in ((), ((5., 60.),)):
                settings = se.Settings(colour=(row,))
                clip = Clip(4., 8., settings, time_offset=2., local_time=local)
                project = Project(clips=(clip,), tempo_changes=changes)
                baked = clip_settings(clip, settings, project)
                from phosphor.engine.composition import clip_lane_clock
                clock, tempo = clip_lane_clock(clip, project)
                self.assertEqual(baked.colour[0].params[0].clock, clock)
                self.assertEqual(baked.tempo, tempo)
                self.assertTrue(baked.colour[0].params[0].clock)
                self.assertFalse(settings.colour[0].params[0].clock)
                self.assertEqual(b.resolve(project, 6., PREFS)['beam_intensity'], (4., 'scene'))
                self.assertEqual(b.resolve_scene(settings, 100., PREFS)['beam_intensity'], (8., 'scene'))

    def test_display_colour_does_not_bake_geometry_or_fill_audio_cache(self):
        from phosphor.engine import composition as c
        row = b.SceneColourRow('intensity', True, (Param(8., points=((0., 1., 'hold'),)),))
        clip = Clip(0., 4., se.Settings(colour=(row,)))
        before = c._baked_settings.cache_info()
        with patch.object(c, '_baked_geometry', side_effect=AssertionError('display baked geometry')):
            self.assertEqual(b.resolve(Project(clips=(clip,)), 1., PREFS)['beam_intensity'], (8., 'scene'))
        self.assertEqual(c._baked_settings.cache_info(), before)

    def test_colour_history(self):
        before = se.Settings()
        after = replace(before, colour=colour(intensity=2.))
        self.assertNotIn('colour', history.LIVE_FIELDS)
        self.assertEqual(history.with_live(before, after).colour, ())
        self.assertEqual(history.describe_scene(history.SceneState(before), history.SceneState(after)), 'Edit scene colour')
        project = Project(clips=(Clip(0., 4., before),))
        other = replace(project, clips=(replace(project.clips[0], settings=after),))
        self.assertEqual(history.describe(project, other), 'Edit scene colour')

    def test_audio_curve_format_gates(self):
        points = ((0., .5, 'curve', .2, .8), (1., 1., 'linear'))
        tracks = (AudioTrack(pan_points=points, phase_points=points),)
        clip = AudioClip(0., 'absent.wav', 'Test', 0, '', 2., gain_points=points)
        for project in (Project(audio_tracks=tracks), Project(audio_clips=(clip,))):
            doc = pf.project_document(project)
            self.assertEqual(pf.project_from_document(doc), project)
            with self.assertRaisesRegex(ValueError, 'require project version 13'):
                pf.project_from_document(dict(doc, version=12))
        kind, spec = next(iter(EFFECTS.items()))
        field = next(f for f in spec.fields if f.low is not None)
        effect = with_lane(new_effect(kind), field.name, points)
        project = Project(audio_tracks=(AudioTrack(effects=(effect,)),))
        doc = pf.project_document(project)
        self.assertEqual(pf.project_from_document(doc), project)
        with self.assertRaisesRegex(ValueError, 'require project version 13'):
            pf.project_from_document(dict(doc, version=12))



class RangeTests(unittest.TestCase):
    def test_ranges_match_appearance(self):
        from phosphor.display.glow_trail import VISUAL_RANGES
        from phosphor.display.phosphor import PROFILE_RANGES
        self.assertEqual(b.SCALAR_RANGES, dict(intensity=VISUAL_RANGES['beam_intensity'],
                                                        decay_time=PROFILE_RANGES['afterglow_time']))


if __name__ == '__main__': unittest.main()
