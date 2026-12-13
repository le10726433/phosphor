"""Qt-free display mappings: presets, exact defaults and line-trace units."""
import unittest
from dataclasses import replace

from phosphor.display.frame_step import beam_profile, line_trace_values
from phosphor.display.phosphor import phosphor_profile, phosphor_uniforms, DEFAULT_CUSTOM_PROFILE, PHOSPHOR_NAMES, PHOSPHOR_OFF
from phosphor.engine import beam_lanes as b
from phosphor.engine.composition import Project, Clip
from phosphor.engine.signal_engine import Settings
from phosphor.engine.transforms import Param


def colour_row(name, value):
    values = ((value,) if name in b.SCALAR_LANES else
              b.oklch_to_colour_units(b.oklab_to_oklch(b.srgb_to_oklab(b.hex_to_srgb(value)))))
    return b.SceneColourRow(name, True, tuple(Param(float(v)) for v in values))


class BeamDisplayTests(unittest.TestCase):
    def test_line_trace_units_and_clamps(self):
        prefs = dict(glow_intensity=1.5, beam_intensity=5., glow_decay=.4)
        self.assertEqual(line_trace_values(prefs, None), {})
        self.assertEqual(line_trace_values(prefs, {}), {})
        self.assertEqual(line_trace_values(prefs, {'flash_color': '#ff0000', 'afterglow_color': '#ffffff'}), {})
        self.assertEqual(line_trace_values(prefs, {'beam_intensity': 10., 'afterglow_time': .2}),
                         dict(glow_intensity=3., glow_decay=.2))
        self.assertEqual(line_trace_values(prefs, {'beam_intensity': 2.5}), dict(glow_intensity=.75))
        self.assertEqual(line_trace_values(prefs, {'beam_intensity': 64., 'afterglow_time': 5.}),
                         dict(glow_intensity=3., glow_decay=2.))
        self.assertEqual(line_trace_values(prefs, {'beam_intensity': -1., 'afterglow_time': -1.}),
                         dict(glow_intensity=0., glow_decay=0.))
        self.assertEqual(prefs, dict(glow_intensity=1.5, beam_intensity=5., glow_decay=.4))

    def test_no_beam_is_exact_old_uniforms(self):
        for name in PHOSPHOR_NAMES:
            if name == PHOSPHOR_OFF: continue
            profile = phosphor_profile(name, '#abcdef', DEFAULT_CUSTOM_PROFILE)
            for beam in (None, {}):
                result, intensity = beam_profile(profile, 5., beam)
                self.assertIs(result, profile)
                self.assertEqual(phosphor_uniforms(result, 1/60, intensity),
                                 phosphor_uniforms(profile, 1/60, 5.))

    def test_resolved_values_override_presets_without_mutation(self):
        settings = Settings(colour=tuple(colour_row(name, value) for name, value in (
            ('intensity', 12.), ('decay_time', .8), ('flash_color', '#ff0000'), ('decay_color', '#0000ff'))))
        state = b.resolve_scene(settings, 0., dict(beam_intensity=5., **DEFAULT_CUSTOM_PROFILE))
        values = {key: value for key, (value, _) in state.items()}
        for name in PHOSPHOR_NAMES:
            if name == PHOSPHOR_OFF: continue
            profile = phosphor_profile(name, '#abcdef', DEFAULT_CUSTOM_PROFILE)
            before = dict(profile)
            result, intensity = beam_profile(profile, 5., values)
            self.assertEqual(profile, before)
            self.assertIsNot(result, profile)
            self.assertEqual(intensity, 12.)
            self.assertEqual(result, dict(before, afterglow_time=.8, flash_color='#ff0000', afterglow_color='#0000ff'))
            partial, intensity = beam_profile(profile, 5., {'afterglow_time': .2})
            self.assertEqual(partial, dict(before, afterglow_time=.2))
            self.assertEqual(intensity, 5.)

    def test_lane_presence_cached_by_identity(self):
        project = Project(clips=(Clip(0., 4., Settings()),))
        b._has_project_beam.cache_clear()
        self.assertFalse(b.has_project_beam(project))
        before = b._has_project_beam.cache_info().misses
        self.assertFalse(b.has_project_beam(project))
        self.assertEqual(b._has_project_beam.cache_info().misses, before)
        scene = Settings(colour=(colour_row('intensity', 2.),))
        self.assertTrue(b.has_project_beam(replace(project, clips=(replace(project.clips[0], settings=scene),))))
        self.assertTrue(b.has_project_beam(replace(project, beam=(('intensity', b.one_node(2.)),))))
        off = replace(scene, colour=(replace(scene.colour[0], on=False),))
        self.assertFalse(b.has_project_beam(replace(project, clips=(replace(project.clips[0], settings=off),))))


if __name__ == '__main__': unittest.main()
