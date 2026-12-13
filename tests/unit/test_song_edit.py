"""Insert-bar engine: splitting, shifting, lane gaps, limits and round-trip numbers."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
import soundfile

from phosphor.engine import audio_clips, automation, beam_lanes, lane_access
from phosphor.engine.audio_clips import AudioTrack, MAX_AUDIO_CLIPS
from phosphor.engine.composition import (MAX_CLIPS, MAX_NOTES, Clip, Note, Project, render_song)
from phosphor.engine.function_plot import FunctionPlot, PARAMETRIC_OBJECT
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.song_edit import (_delete_lane, _insert_lane, bar_range_info, delete_bars,
                                       insert_bars, insert_info)
from phosphor.engine.track_effects import new_effect, with_lane
from phosphor.engine.transforms import Param

RATE = 48000
MACHINE = Settings(sample_rate=RATE, switch_sweep_ms=0.)


class SongEditTests(unittest.TestCase):
    def test_curve_lane_bar_edits_preserve_both_sides(self):
        points = ((0., .2, 'curve', .9, .1), (12., .8, 'linear'))
        inserted = _insert_lane(points, 4., 4.)
        deleted = _delete_lane(points, 4., 8.)
        for t in np.linspace(0., 3.99, 41):
            self.assertAlmostEqual(automation.gain_at(points, (1., 0.), t), automation.gain_at(inserted, (1., 0.), t))
            self.assertAlmostEqual(automation.gain_at(points, (1., 0.), t), automation.gain_at(deleted, (1., 0.), t))
        for t in np.linspace(8., 12., 41):
            self.assertAlmostEqual(automation.gain_at(points, (1., 0.), t), automation.gain_at(inserted, (1., 0.), t+4.))
            self.assertAlmostEqual(automation.gain_at(points, (1., 0.), t), automation.gain_at(deleted, (1., 0.), t-4.))
        self.assertEqual(_insert_lane(points, 0., 4.)[0][2:], points[0][2:])
        self.assertEqual(_delete_lane(points, 0., 4.)[1][2], 'curve')

    def test_project_beam_moves_with_bars(self):
        scalar = beam_lanes.BeamLane(((0., 1., 'curve', 20., 2.), (16., 40., 'linear')), 'v+t')
        color = beam_lanes.BeamLane(((0., '#ff0000', 'linear'), (16., '#00ff00', 'hold')))
        project = Project(clips=(Clip(0., 20., Settings()),),
                          beam=(('flash_color', color), ('intensity', scalar)))
        inserted = dict(insert_bars(project, 2, 1).beam)
        deleted = dict(delete_bars(project, 2, 1).beam)
        self.assertEqual(inserted['intensity'].function, 'v+t')
        self.assertEqual(inserted['flash_color'].points[-1][0], 20.)
        self.assertEqual(deleted['flash_color'].points[-1][0], 12.)
        self.assertEqual(beam_lanes.color_value(deleted['flash_color'], 4., 0., '#ffffff'),
                         beam_lanes.color_value(color, 8., 0., '#ffffff'))
        for t in np.linspace(8., 16., 41):
            expected = automation.gain_at(scalar.points, (1., 0.), t)
            self.assertAlmostEqual(automation.gain_at(inserted['intensity'].points, (1., 0.), t+4.), expected)
            self.assertAlmostEqual(automation.gain_at(deleted['intensity'].points, (1., 0.), t-4.), expected)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        audio_clips.clear_decoded(); self.addCleanup(audio_clips.clear_decoded)
        t = np.arange(round(3.0 * RATE)) / RATE
        samples = np.column_stack((.4 * np.sin(2 * np.pi * 220 * t),
                                   .3 * np.cos(2 * np.pi * 330 * t))).astype('float32')
        self.path = self.root / 'tone.wav'
        soundfile.write(self.path, samples, RATE, subtype='FLOAT')
        self.scene = Settings(shapes=(Shape(solid=PARAMETRIC_OBJECT,
                                            plot=FunctionPlot('sin(p)', 'cos(p)')),))

    def assert_shifted(self, old, new, point_s, gap_s, span_s):
        before = np.arange(round(point_s * RATE)) / RATE
        self.assertTrue(np.array_equal(render_song(before, old, MACHINE),
                                       render_song(before, new, MACHINE)))
        after = point_s + np.arange(round(span_s * RATE)) / RATE
        self.assertTrue(np.allclose(render_song(after, old, MACHINE),
                                    render_song(after + gap_s, new, MACHINE),
                                    atol=1e-9, rtol=0))
        gap = point_s + np.arange(round(gap_s * RATE)) / RATE
        self.assertTrue(np.all(render_song(gap, new, MACHINE) == 0))

    def assert_closed(self, old, new, start_s, removed_s, span_s):
        before = np.arange(round(start_s * RATE)) / RATE
        self.assertTrue(np.array_equal(render_song(before, old, MACHINE),
                                       render_song(before, new, MACHINE)))
        after_old = start_s + removed_s + np.arange(round(span_s * RATE)) / RATE
        after_new = start_s + np.arange(round(span_s * RATE)) / RATE
        self.assertTrue(np.allclose(render_song(after_old, old, MACHINE),
                                    render_song(after_new, new, MACHINE),
                                    atol=1e-9, rtol=0))

    def test_insert_mid_song_sounds_the_same_around_the_gap(self):
        track = AudioTrack(pan_points=((1., .2, 'linear'), (7., .8, 'linear')),
                           phase_points=((1., .3, 'linear'), (7., .9, 'linear')),
                           effects=(new_effect('saturate'),))
        audio = audio_clips.audio_clip_from_file(self.path, 10.)
        project = Project(
            notes=(Note(1., 2., 60, velocity=.5), Note(10., 2., 62), Note(10., 2., 67)),
            clips=(Clip(0., 7., self.scene, mode='mixed'),
                   Clip(9., 7., self.scene, mode='mixed'),
                   Clip(16., 4., self.scene, mode='mixed', muted=True)),
            chords=True, velocity=True, audio_clips=(audio,), audio_tracks=(track,))
        new = insert_bars(project, 3, 2)
        self.assertEqual([(c.start, c.length) for c in new.clips],
                         [(0., 7.), (17., 7.), (24., 4.)])
        self.assertEqual([n.start for n in new.notes], [1., 18., 18.])
        self.assertEqual(new.audio_clips[0].start, 18.)
        self.assert_shifted(project, new, 4., 4., 4.)

    def test_effect_lane_keeps_its_curve_across_the_gap(self):
        effect = with_lane(new_effect('saturate'), 'drive', ((1., .2, 'linear'), (7., .8, 'linear')))
        audio = audio_clips.audio_clip_from_file(self.path, 10.)
        project = Project(audio_clips=(audio,), audio_tracks=(AudioTrack(effects=(effect,)),))
        new = insert_bars(project, 3, 2)
        self.assertEqual(new.audio_tracks[0].effects[0].lanes,
                         (('drive', ((1., .2, 'linear'), (4., .5, 'hold'), (8., .5, 'linear'),
                                     (11., .8, 'linear'))),))
        # Effect lanes are read on a 1 ms control grid, floor(t / 0.001): t and t + 4 s can fall in
        # neighbouring steps by float rounding, so a sample may take the next step's value.
        after = 4. + np.arange(4 * RATE) / RATE
        old, moved = render_song(after, project, MACHINE), render_song(after + 4., new, MACHINE)
        self.assertLess(np.abs(old - moved).max(), 5e-4)
        self.assertLess(np.mean(np.abs(old - moved) > 1e-9), .01)

    def test_insert_at_bar_one_moves_everything(self):
        project = Project(
            notes=(Note(0., 2., 60),), clips=(Clip(0., 12., self.scene, mode='mixed'),),
            markers=((0., 'A'),), tempo_changes=((8., 60.),),
            meter_changes=((0, 3, 4), (4, 4, 4)))
        new = insert_bars(project, 1, 1)
        self.assertEqual(new.clips[0].start, 3.)
        self.assertEqual(new.notes[0].start, 3.)
        self.assertEqual(new.markers, ((3., 'A'),))
        self.assertEqual(new.tempo_changes, ((11., 60.),))
        self.assertEqual(new.meter_changes, ((0, 3, 4), (5, 4, 4)))
        self.assertEqual(new.bpm, project.bpm)
        self.assert_shifted(project, new, 0., 1.5, 3.)

    def test_tempo_and_meter_change_exactly_at_the_point_move_to_the_end_of_the_gap(self):
        project = Project(clips=(Clip(0., 20., self.scene, mode='mixed'),),
                          tempo_changes=((8., 60.),), meter_changes=((2, 3, 4),))
        self.assertEqual(insert_info(project, 3, 2), (8., 8., 4.))
        new = insert_bars(project, 3, 2)
        self.assertEqual(new.tempo_changes, ((16., 60.),))
        self.assertEqual(new.meter_changes, ((4, 3, 4),))

    def test_odd_meter_inserts_its_bar_length(self):
        project = Project(meter_changes=((0, 7, 8),), tempo_changes=((20., 60.),))
        self.assertEqual(insert_info(project, 2, 2), (3.5, 7., 3.5))
        new = insert_bars(project, 2, 2)
        self.assertEqual(new.tempo_changes, ((27., 60.),))
        self.assertEqual(new.meter_changes, ((0, 7, 8),))

    def test_crossing_scene_clip_is_split_and_continues(self):
        project = Project(clips=(Clip(0., 16., self.scene, mode='mixed',
                                      lanes=(('drawing_gain',
                                              ((0., .2, 'linear'), (16., 1., 'linear'))),)),))
        new = insert_bars(project, 3, 1)
        self.assertEqual([(c.start, c.length) for c in new.clips], [(0., 8.), (12., 8.)])
        self.assertEqual(new.clips[1].time_offset, 8.)
        self.assert_shifted(project, new, 4., 2., 4.)

    def test_bar_edits_shift_scene_colour_lanes_when_splitting(self):
        points = ((0., .25, 'linear'), (16., 1., 'linear'))
        # Include an off row: it retains its automation through the edit too.
        rows = (beam_lanes.SceneColourRow('intensity', True, (Param(4., points=points),)),
                beam_lanes.SceneColourRow('flash_color', False,
                                         (Param(240., points=points), Param(.2), Param(.7))))
        from phosphor.engine.transforms import new_transform
        step = new_transform('Scale')
        step = step.with_param('x', replace(step.param('x'), points=points))
        clip = Clip(0., 16., replace(self.scene, colour=rows, scene_stack=(step,)), mode='mixed')
        project = Project(clips=(clip,))
        for edited, origin, start in ((insert_bars(project, 3, 1), 8., 12.),
                                      (delete_bars(project, 2, 1), 8., 4.)):
            with self.subTest(start=start):
                self.assertEqual(edited.clips[1].start, start)
                for key in (('scene_colour', 'intensity', 'value'), ('scene_colour', 'flash_color', 'hue')):
                    self.assertEqual(lane_access.get_points(edited.clips[1], key),
                                     lane_access.shift_lane(points, -origin))
                    self.assertIs(lane_access.get_points(clip, key), points)
                self.assertFalse(edited.clips[1].settings.colour[1].on)
                for piece in edited.clips:
                    expected = lane_access.get_points(piece, ('scene_transform', 0, 'x'))
                    for key in (('scene_colour', 'intensity', 'value'), ('scene_colour', 'flash_color', 'hue')):
                        self.assertEqual(lane_access.get_points(piece, key), expected)

    def test_local_clip_origin_before_point_across_a_tempo_change(self):
        project = Project(tempo_changes=((4., 60.),),
                          clips=(Clip(0., 16., self.scene, mode='mixed'),))
        new = insert_bars(project, 3, 1)
        self.assertEqual(new.clips[1].start, 12.)
        self.assertEqual(new.clips[1].time_offset, 6.)
        self.assert_shifted(project, new, 6., 4., 4.)

    def test_crossing_note_is_split_and_the_right_part_has_no_glide(self):
        project = Project(notes=(Note(6., 4., 69, glide=1.),))
        new = insert_bars(project, 3, 1)
        self.assertEqual(new.notes, (Note(6., 2., 69, glide=1.), Note(12., 2., 69, glide=0.)))

    def test_crossing_audio_clip_is_split_and_keeps_its_file_offset(self):
        clip = replace(audio_clips.audio_clip_from_file(self.path, 6.),
                       gain_points=((.5, .2, 'linear'), (2.5, .8, 'linear')))
        project = Project(audio_clips=(clip,))
        new = insert_bars(project, 3, 1)
        self.assertEqual(len(new.audio_clips), 2)
        right = new.audio_clips[1]
        self.assertEqual((right.start, right.offset), (12., 1.))
        self.assert_shifted(project, new, 4., 2., 2.)

    def test_markers_and_loop(self):
        project = Project(markers=((4., 'A'), (8., 'B'), (12., 'C')))
        new = insert_bars(project, 3, 1)
        self.assertEqual(new.markers, ((4., 'A'), (12., 'B'), (16., 'C')))
        loop = insert_bars(Project(loop=True, loop_start=4., loop_end=12.), 3, 1)
        self.assertEqual((loop.loop_start, loop.loop_end), (4., 16.))
        loop = insert_bars(Project(loop=True, loop_start=0., loop_end=8.), 3, 1)
        self.assertEqual((loop.loop_start, loop.loop_end), (0., 8.))
        loop = insert_bars(Project(loop=True, loop_start=8., loop_end=12.), 3, 1)
        self.assertEqual((loop.loop_start, loop.loop_end), (12., 16.))

    def test_insert_lane_cases(self):
        self.assertEqual(_insert_lane(((5., .2, 'linear'), (7., .8, 'hold')), 4., 2.),
                         ((7., .2, 'linear'), (9., .8, 'hold')))
        self.assertEqual(_insert_lane(((1., .2, 'linear'), (3., .8, 'hold')), 4., 2.),
                         ((1., .2, 'linear'), (3., .8, 'hold')))
        self.assertEqual(_insert_lane(((2., .2, 'linear'), (4., .5, 'linear'), (6., .9, 'hold')),
                                      4., 2.),
                         ((2., .2, 'linear'), (4., .5, 'hold'), (6., .5, 'linear'),
                          (8., .9, 'hold')))
        self.assertEqual(_insert_lane(((1., .2, 'linear'), (3., .6, 'hold'), (7., .6, 'hold')),
                                      4., 2.),
                         ((1., .2, 'linear'), (3., .6, 'hold'), (4., .6, 'hold'),
                          (6., .6, 'hold'), (9., .6, 'hold')))
        self.assertEqual(_insert_lane(((1., .2, 'linear'), (7., .8, 'linear')), 4., 2.),
                         ((1., .2, 'linear'), (4., .5, 'hold'), (6., .5, 'linear'),
                          (9., .8, 'linear')))

    def test_limits_refuse_and_leave_the_project_unchanged(self):
        long_clip = Project(clips=(Clip(0., 99990., self.scene, mode='mixed'),))
        self.assertRaises(ValueError, insert_bars, long_clip, 1, 4)

        clips = (Clip(7., 2., self.scene, mode='mixed'),) + tuple(
            Clip(float(9 + i), 1., self.scene, mode='mixed') for i in range(MAX_CLIPS - 1))
        self.assertRaises(ValueError, insert_bars, Project(clips=clips), 3, 1)

        notes = (Note(7., 2., 60),) + tuple(Note(0., 1., 60) for _ in range(MAX_NOTES - 1))
        self.assertRaises(ValueError, insert_bars, Project(notes=notes), 3, 1)

        base = audio_clips.audio_clip_from_file(self.path, 0.)
        audio = [replace(base, start=float(i * 3), duration=.5) for i in range(MAX_AUDIO_CLIPS)]
        audio[4] = replace(base, start=7., duration=3.)
        self.assertRaises(ValueError, insert_bars, Project(audio_clips=tuple(audio)), 3, 1)

        project = Project(clips=(Clip(0., 4., self.scene, mode='mixed'),))
        before = replace(project)
        for bar, count in ((3, 0), (3, 65), (3, 1.5), (3, True), (0, 1)):
            with self.assertRaises(ValueError):
                insert_bars(project, bar, count)
            self.assertEqual(project, before)

    def test_insert_info_matches_insert(self):
        project = Project(clips=(Clip(10., 2., self.scene, mode='mixed'),),
                          audio_tracks=(AudioTrack(pan_points=((1., .2, 'linear'),
                                                               (7., .8, 'linear'))),))
        self.assertEqual(insert_info(project, 3, 2), (8., 8., 4.))
        self.assertEqual(bar_range_info(project, 3, 2), (8., 8., 4.))
        new = insert_bars(project, 3, 2)
        self.assertEqual(new.clips[0].start - project.clips[0].start, 8.)
        self.assertEqual(new.audio_tracks[0].pan_points[-1][0]
                         - project.audio_tracks[0].pan_points[-1][0], 4.)

    def test_delete_mid_song_sounds_the_same_around_the_cut(self):
        track = AudioTrack(pan_points=((1., .2, 'linear'), (11., .8, 'linear')),
                           phase_points=((1., .3, 'linear'), (11., .9, 'linear')))
        project = Project(
            notes=(Note(1., 2., 60, velocity=.5), Note(10., 2., 62), Note(18., 2., 64)),
            clips=(Clip(0., 7., self.scene, mode='mixed'),
                   Clip(8., 8., self.scene, mode='mixed'),
                   Clip(17., 7., self.scene, mode='mixed')),
            markers=((12., 'inside'), (18., 'after')),
            audio_clips=(audio_clips.audio_clip_from_file(self.path, 18.),),
            audio_tracks=(track,))
        new = delete_bars(project, 3, 2)
        self.assertEqual([(c.start, c.length) for c in new.clips], [(0., 7.), (9., 7.)])
        self.assertEqual([n.start for n in new.notes], [1., 10.])
        self.assertEqual(new.markers, ((10., 'after'),))
        self.assertEqual(new.audio_clips[0].start, 10.)
        pan = new.audio_tracks[0].pan_points
        self.assertEqual([(round(t, 9), round(v, 9), s) for t, v, s in pan],
                         [(1., .2, 'linear'), (4., .38, 'hold'), (4., .62, 'linear'),
                          (7., .8, 'linear')])
        self.assert_closed(project, new, 4., 4., 4.)

    def test_round_trip_with_nothing_crossing(self):
        audio = replace(audio_clips.audio_clip_from_file(self.path, 20.), duration=1.)
        project = Project(
            clips=(Clip(0., 4., self.scene, mode='mixed'),
                   Clip(12., 2., self.scene, mode='mixed')),
            notes=(Note(2., 1., 60), Note(12., 1., 62)),
            audio_clips=(audio,),
            audio_tracks=(AudioTrack(pan_points=((10., .2, 'linear'), (12., .8, 'linear')),
                                     phase_points=((1., .3, 'linear'), (2., .9, 'linear'))),),
            markers=((4., 'A'), (14., 'B')),
            loop=True, loop_start=4., loop_end=20.,
            tempo_changes=((8., 60.), (20., 90.)),
            meter_changes=((5, 3, 4),))
        for k in (1, 3):
            for n in (1, 2):
                self.assertEqual(delete_bars(insert_bars(project, k, n), k, n), project)

        meter_project = Project(
            clips=(Clip(0., 4., self.scene, mode='mixed'),
                   Clip(20., 2., self.scene, mode='mixed')),
            notes=(Note(20., 1., 60),),
            audio_clips=(replace(audio_clips.audio_clip_from_file(self.path, 20.), duration=1.),),
            markers=((4., 'A'), (20., 'B')),
            loop=True, loop_start=4., loop_end=20.,
            tempo_changes=((8., 60.),),
            meter_changes=((0, 3, 4), (4, 4, 4)))
        for n in (1, 2):
            self.assertEqual(delete_bars(insert_bars(meter_project, 1, n), 1, n), meter_project)

    def test_delete_bar_one(self):
        project = Project(clips=(Clip(0., 4., self.scene, mode='mixed'),
                                 Clip(4., 4., self.scene, mode='mixed')),
                          tempo_changes=((4., 60.),))
        new = delete_bars(project, 1, 1)
        self.assertEqual([(c.start, c.length) for c in new.clips], [(0., 4.)])
        self.assertEqual(new.bpm, 60.)
        self.assertEqual(new.tempo_changes, ())

    def test_tempo_and_meter_inside_the_range(self):
        clip = Clip(0., 4., self.scene, mode='mixed')
        project = Project(clips=(clip,), tempo_changes=((10., 90.),))
        self.assertEqual(delete_bars(project, 3, 2).tempo_changes, ((8., 90.),))

        project = Project(clips=(clip,), tempo_changes=((16., 60.),))
        self.assertEqual(delete_bars(project, 3, 2).tempo_changes, ((8., 60.),))

        project = Project(clips=(clip,), meter_changes=((3, 3, 4),))
        self.assertEqual(delete_bars(project, 3, 2).meter_changes, ((2, 3, 4),))

        project = Project(clips=(clip,), meter_changes=((4, 3, 4),))
        self.assertEqual(delete_bars(project, 3, 2).meter_changes, ((2, 3, 4),))

    def test_crossing_items_are_split_at_both_edges(self):
        clip = Clip(6., 12., self.scene, mode='mixed', local_time=True)
        project = Project(clips=(clip,))
        new = delete_bars(project, 3, 2)
        self.assertEqual([(c.start, c.length) for c in new.clips], [(6., 2.), (8., 2.)])
        self.assertEqual(new.clips[1].time_offset, 10.)
        self.assert_closed(project, new, 4., 4., 1.)

        guard = Clip(0., 4., self.scene, mode='mixed')
        project = Project(clips=(guard,), notes=(Note(6., 12., 60, glide=4.),))
        new = delete_bars(project, 3, 2)
        self.assertEqual(new.notes, (Note(6., 2., 60, glide=2.), Note(8., 2., 60, glide=0.)))

        t = np.arange(9 * RATE) / RATE
        long_path = self.root / 'long.wav'
        soundfile.write(long_path, np.column_stack((.3 * np.sin(2 * np.pi * 110 * t),) * 2).astype('float32'),
                        RATE, subtype='FLOAT')
        audio = replace(audio_clips.audio_clip_from_file(long_path, 6.), duration=6.)
        project = Project(clips=(guard,), audio_clips=(audio,))
        new = delete_bars(project, 3, 2)
        self.assertEqual(len(new.audio_clips), 2)
        right = new.audio_clips[1]
        self.assertEqual((right.start, right.offset), (8., 5.))
        self.assert_closed(project, new, 4., 4., 1.)

    def test_delete_lane_cases(self):
        self.assertEqual(_delete_lane(((1., .2, 'linear'), (3., .8, 'hold')), 4., 8.),
                         ((1., .2, 'linear'), (3., .8, 'hold')))
        self.assertEqual(_delete_lane(((10., .2, 'linear'), (12., .8, 'hold')), 4., 8.),
                         ((6., .2, 'linear'), (8., .8, 'hold')))
        self.assertEqual(_delete_lane(((4., .25, 'linear'), (12., .75, 'linear')), 4., 8.),
                         ((4., .25, 'hold'), (4., .5, 'linear'), (8., .75, 'linear')))
        self.assertEqual(_delete_lane(((0., 0., 'linear'), (16., .8, 'linear')), 4., 8.),
                         ((0., 0., 'linear'), (4., .2, 'hold'), (4., .4, 'linear'),
                          (12., .8, 'linear')))
        self.assertEqual(_delete_lane(((1., .2, 'hold'), (8., .4, 'hold'),
                                       (8., .9, 'linear')), 4., 8.),
                         ((1., .2, 'hold'), (4., .2, 'hold'), (4., .9, 'linear')))

    def test_loop_shrinks_or_clears(self):
        clip = Clip(0., 4., self.scene, mode='mixed')
        project = Project(clips=(clip,), loop=True, loop_start=4., loop_end=20.)
        new = delete_bars(project, 3, 2)
        self.assertEqual((new.loop, new.loop_start, new.loop_end), (True, 4., 12.))
        project = Project(clips=(clip,), loop=True, loop_start=10., loop_end=14.)
        new = delete_bars(project, 3, 2)
        self.assertEqual((new.loop, new.loop_start, new.loop_end), (False, 0., 16.))
        project = Project(clips=(clip,), loop=True, loop_start=12., loop_end=20.)
        new = delete_bars(project, 3, 2)
        self.assertEqual((new.loop, new.loop_start, new.loop_end), (True, 8., 12.))

    def test_delete_refuses_and_leaves_the_project_unchanged(self):
        project = Project(clips=(Clip(0., 4., self.scene, mode='mixed'),))
        before = replace(project)
        with self.assertRaisesRegex(ValueError, 'one scene clip'):
            delete_bars(project, 1, 1)
        self.assertEqual(project, before)

        project = Project(clips=(Clip(20., 2., self.scene, mode='mixed'),))
        before = replace(project)
        for bar, count in ((3, 0), (3, 65), (3, 1.5), (3, True), (0, 1)):
            with self.assertRaises(ValueError):
                delete_bars(project, bar, count)
            self.assertEqual(project, before)

        clips = (Clip(4., 16., self.scene, mode='mixed'),) + tuple(
            Clip(20. + i, 1., self.scene, mode='mixed') for i in range(MAX_CLIPS - 1))
        project = Project(clips=clips)
        before = replace(project)
        self.assertRaises(ValueError, delete_bars, project, 3, 2)
        self.assertEqual(project, before)


    def test_audio_clip_starting_a_hair_before_an_edge_moves_with_it(self):
        # beats(seconds(4.)) rounds to 3.9999999999999996 with this map (Gemini review, IB).
        project = Project(bpm=127., tempo_changes=((3., 97.),), clips=(Clip(0., 16., self.scene, mode='mixed'),))
        start = float(project.beats(project.seconds(4.)))
        self.assertLess(start, 4.)
        clip = replace(audio_clips.audio_clip_from_file(self.path, start), duration=1.)
        project = replace(project, audio_clips=(clip,))
        inserted = insert_bars(project, 2, 1)
        self.assertEqual(len(inserted.audio_clips), 1)
        self.assertGreater(inserted.audio_clips[0].start, 7.9)
        deleted = delete_bars(project, 2, 1)
        self.assertEqual(deleted.audio_clips, ())

    def test_delete_lane_times_never_decrease(self):
        # A_s = 0.1 and B_s = 1.0: 1.0 - 0.9 rounds below 0.1 (Gemini review, IB).
        project = Project(bpm=300., meter_changes=((0, 1, 8), (1, 9, 8)),
                          clips=(Clip(0., 4., self.scene, mode='mixed'),),
                          audio_tracks=(AudioTrack(pan_points=((0., .2, 'linear'), (1., .8, 'linear'))),))
        points = delete_bars(project, 2, 1).audio_tracks[0].pan_points
        self.assertEqual([t for t, _, _ in points], sorted(t for t, _, _ in points))


if __name__ == '__main__':
    unittest.main()
