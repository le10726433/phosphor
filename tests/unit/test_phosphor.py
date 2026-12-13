"""Phosphor presets, energy deposits and preference handling, without Qt or a GPU."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from phosphor.storage.app_paths import ASSETS_DIR, PACKAGE_DIR
import numpy as np
from phosphor.storage.app_files import DEFAULT_PREFERENCES, validated_preferences
from phosphor.display.phosphor import (ENERGY_SCALE, BEAM_GAUSSIAN, BEAM_HARD, MAX_SIGMA, MIN_SIGMA, PHOSPHORS, PHOSPHOR_OFF, PHOSPHOR_PALETTE, beam_uniforms,
                      SPOT_TRIANGLES, BLOOM_PEAK, bloom_uniforms, PHOSPHOR_CUSTOM, DEFAULT_CUSTOM_PROFILE, afterglow_level_at,
                      decay_preview, phosphor_profile, preset_profile, validated_profile, deposit_vertices, gaussian_beam, new_sample_count, phosphor_uniforms, stroke_deposit)
from phosphor.display.phosphor import FWHM_TO_SIGMA, REFERENCE_FRAME, frame_gain, spot_deposit, view_scale
from phosphor.display.frame_step import step_display
from phosphor.display.phosphor import (P7, QUALITY_LOW, QUALITY_MEDIUM, QUALITY_HIGH, QUALITY_ULTRA,
                                      P7_CASCADE, POWER_LAW, _decay_step, hex_color)


class DisplayScaleTests(unittest.TestCase):
    def test_view_scale_uses_logical_short_side_and_clamps_empty_views(self):
        for size, expected in (((720, 1080), 1.), ((1080, 360), .5),
                               ((2160, 3840), 3.), ((0, 0), 1/720), ((-10, 20), 1/720)):
            self.assertEqual(view_scale(*size), expected)

    def test_reference_scale_keeps_legacy_levels_and_gaussian_formula(self):
        points = np.array([(0., 0.), (2., 0.), (10., 0.)], dtype=np.float32)
        for strength in (0., .5, 1.):
            result = stroke_deposit(points, 3., 1., strength, view_scale=1.)
            expected = np.repeat(np.clip(np.rint(ENERGY_SCALE/np.maximum(np.array([2., 8.], dtype=np.float32), 3.)**strength), 0, 255), 6)
            np.testing.assert_array_equal(result['r'], expected)
            np.testing.assert_array_equal(result, stroke_deposit(points, 3., 1., strength))
            for ratio in (1., 1.5, 2.):
                thickness = 6.
                core = min(thickness, max(min(thickness, 1.), thickness*ENERGY_SCALE/(255*max(thickness, .5)**strength)))
                target = min(8., max(1., thickness*ratio*FWHM_TO_SIGMA))
                sigma = max(1., math.sqrt(max(0., target**2-(core*ratio)**2/12)))
                self.assertEqual(gaussian_beam(thickness, ratio, strength, view_scale=1.), (core, sigma))
        held = np.zeros((3, 2))
        spot = spot_deposit(held, np.zeros(2), 4., 1., view_scale=1.)
        self.assertEqual(set(spot['r']), {round(2*ENERGY_SCALE/4.)})

    def test_reference_figure_has_identical_moving_and_spot_levels(self):
        points = np.array([(0., 0.), (2., 0.), (10., 0.), (10., 0.)])
        for strength in (0., .5, 1.):
            baseline = deposit_vertices(points, 4., strength)
            for s in (.5, 1., 3.):
                actual = deposit_vertices(points*s, 4.*s, strength, view_scale=s)
                np.testing.assert_array_equal(actual['r'], baseline['r'])
                np.testing.assert_allclose(actual['x']/s, baseline['x'], atol=1e-5)
                np.testing.assert_allclose(actual['y']/s, baseline['y'], atol=1e-5)
                spots = spot_deposit(np.zeros((3, 2)), np.zeros(2), 4.*s, 1., view_scale=s)
                self.assertEqual(set(spots['r']), {75})

    def test_gaussian_core_and_unclamped_sigma_follow_scale_and_dpr(self):
        core, sigma = gaussian_beam(6., 1.)
        for s in (.5, 1., 3.):
            for ratio in (1., 2.):
                actual_core, actual_sigma = gaussian_beam(6.*s, ratio, view_scale=s)
                self.assertAlmostEqual(actual_core, core*s)
                self.assertAlmostEqual(actual_sigma, sigma*s*ratio)
                self.assertGreater(actual_sigma, MIN_SIGMA)
                self.assertLess(actual_sigma, MAX_SIGMA)

    def test_thin_hard_edge_preserves_energy_when_floored_to_one_pixel(self):
        points = [(0., 0.), (20., 0.)]
        for ratio in (1., 2.):
            true_width = .25
            width = max(true_width, 1/ratio)
            actual = stroke_deposit(points, width, 1., 0., energy_width=true_width, view_scale=.5)
            self.assertAlmostEqual(float(actual['r'][0])*width, ENERGY_SCALE*true_width, delta=.5)

    def test_bloom_gain_and_shader_radius_at_large_scales(self):
        source = (ASSETS_DIR/'shaders'/'phosphor_bloom_blur.frag').read_text(encoding='utf-8')
        self.assertIn('MAX_RADIUS = 32', source)
        for ratio in (1., 2.):
            baseline = bloom_uniforms(True, 3., 24., 1.5, ratio, 720, 720)
            for s in (.5, 1., 3., 6.):
                u = bloom_uniforms(True, 3.*s, 24.*s, 1.5, ratio, 720*s, 720*s, view_scale=s)
                self.assertEqual(u['bloomGain'], baseline['bloomGain'])
                self.assertLessEqual(3*u['bloomSigma'], 32)
                if s == 1.:
                    self.assertEqual(u, baseline)

    def test_reference_noise_coordinates_and_plain_float_uniform_plumbing(self):
        source = (PACKAGE_DIR/'display'/'qt_phosphor.py').read_text(encoding='utf-8')
        self.assertEqual(source.count('Qt.vector2d(root.width/root.viewScale, root.height/root.viewScale)'), 2)
        self.assertIn('property real viewScale: 1', source)

    def test_frame_step_uses_scope_size_and_preserves_thin_hard_edge_energy(self):
        points = np.array([(0., 0.), (10., 0.)])
        scope = SimpleNamespace(width=lambda: 360., height=lambda: 900., screen_points=lambda: points)
        # Deliberately unrelated window dimensions: the scope determines the scale.
        view = SimpleNamespace(width=lambda: 1200., height=lambda: 1500., devicePixelRatio=lambda: 1.)
        layer = Mock()
        host = SimpleNamespace(scope=scope, view=view, phosphor=layer)
        prefs = dict(DEFAULT_PREFERENCES, phosphor=PHOSPHOR_PALETTE, beam_profile=BEAM_HARD,
                     trace_thickness=.5, trace_interpolation='Off')
        step_display(host, prefs, points, 1, .016)
        vertices, uniforms = layer.step.call_args.args
        self.assertEqual(uniforms['viewScale'], .5)
        self.assertFalse(uniforms['gaussian'])
        self.assertEqual(uniforms['energyTexel'], (1/360, 1/900))
        self.assertEqual(float(vertices['y'].max()-vertices['y'].min()), 1.)
        expected = stroke_deposit(points, 1., 1., prefs['beam_brightness'],
                                  spot_width=.25, energy_width=.25, view_scale=.5)
        np.testing.assert_array_equal(vertices, expected)


class DepositTests(unittest.TestCase):
    def test_only_new_samples_are_deposited(self):
        self.assertEqual(new_sample_count(0, 1, 1920), 0)
        self.assertEqual(new_sample_count(-5, 1, 1920), 0)
        self.assertEqual(new_sample_count(768, 1, 1920), 768)
        self.assertEqual(new_sample_count(768, 4, 7677), 3072)
        self.assertEqual(new_sample_count(10**7, 1, 1920), 1919)
        self.assertEqual(new_sample_count(10, 1, 1), 0)

    def test_deposit_is_additive_and_fast_beam_gets_less_energy(self):
        vertices = stroke_deposit([(0, 0), (1, 0), (2, 0), (102, 0)], 1, 1., 1.)
        self.assertEqual(set(vertices['a']), {0})
        self.assertEqual(set(vertices['b']), {0})
        np.testing.assert_array_equal(vertices['r'], vertices['g'])
        self.assertGreater(vertices['r'][0], vertices['r'][-1])

    def test_strength_zero_is_even(self):
        vertices = stroke_deposit([(0, 0), (1, 0), (200, 0)], 1, 1., 0.)
        self.assertEqual(len(set(vertices['r'])), 1)

    def test_stationary_beam_deposits_one_centred_round_spot(self):
        vertices = deposit_vertices(np.full((100, 2), 7.), 2, 1.)
        self.assertEqual(len(vertices), len(SPOT_TRIANGLES))
        self.assertEqual(set(vertices['r']), {255})
        self.assertAlmostEqual(float(vertices['x'].max()), 8.)
        self.assertAlmostEqual(float(vertices['y'].min()), 6.)

    def test_held_samples_add_energy_until_the_deposit_saturates(self):
        def level(held):
            path = np.concatenate((np.full((held+1, 2), 0.), [(40., 0.)]))
            return int(stroke_deposit(path, 4, 1., 1.)['r'][-1])
        self.assertEqual(level(1), 38)
        self.assertEqual(level(2), 75)
        self.assertEqual(level(50), 255)

    def test_corner_dwell_adds_a_spot_without_losing_the_lines(self):
        path = [(0., 0.), (10., 0.), (10., 0.), (10., 0.), (10., 10.)]
        vertices = stroke_deposit(path, 1, 1., 1.)
        self.assertEqual(len(vertices), 2*6+len(SPOT_TRIANGLES))

    def test_slow_drift_makes_separate_spots_and_a_separate_spot_width(self):
        path = np.column_stack((np.arange(400)*.04, np.zeros(400)))
        self.assertGreater(len(stroke_deposit(path, 2, 1., 1.)), 5*len(SPOT_TRIANGLES))
        spot = deposit_vertices(np.zeros((10, 2)), 1, 1., (), 6.)
        self.assertAlmostEqual(float(spot['x'].max()), 3.)

    def test_glow_bands_add_wider_low_energy_strokes(self):
        points = [(0, 0), (2, 0), (4, 0)]
        core = deposit_vertices(points, 1, 1.)
        both = deposit_vertices(points, 1, 1., ((7, .2), (3, .35)))
        self.assertEqual(len(both), len(core)*3)
        self.assertLess(both['r'][0], core['r'][0])


UNIT = 64/65025
PIXELS = np.arange(256).reshape(16, 16)
PIXEL_KEY = (PIXELS % 16)*73 + (PIXELS // 16)*151


def accumulate_step(fast, slow, u, frame, deposit=0., *, power_law=0., cascade=0., soft_sat=0.):
    """Mirror the feedback shader and both UNORM8 stores over a 16 × 16 patch."""
    if u['stepScale'] == 0:
        return fast, slow
    key = (PIXEL_KEY + (frame % 4091)*197) % 4091
    offset = ((key*key % 4091)*key % 4091 + .5)/4091 - .5

    def pack(value):
        scaled = np.clip(value/64, 0., .99998)*255
        high = np.floor(scaled)
        low = np.clip(np.floor((scaled-high)*255 + offset + .5), 0, 255)
        return (high*255 + low)*UNIT

    fk, sk = u['fastKeep'], u['slowKeep']
    keep = sk + (u['tailKeep']-sk)*power_law*.45/(1+2*slow)
    idle_loss = UNIT*u['idleStepScale']
    bleed = UNIT*(u['stepScale']-u['idleStepScale'])
    def excitation(old, gain):
        return deposit*gain*(1 - soft_sat*np.clip(old/64, 0., .96))
    moved = fast*u['cascadeWeight']*cascade
    return (pack(np.maximum(0., fast*fk-idle_loss) + excitation(fast, u['fastGain']) - bleed),
            pack(np.maximum(0., slow*keep+moved-idle_loss) + excitation(slow, u['slowGain']) - bleed))


def reference_frame(fast, slow, profile, power_law, cascade):
    """Unquantized, no-deposit reference, independent of the display uniforms."""
    fk = math.exp(-REFERENCE_FRAME/profile['flash_time'])
    sk = math.exp(-REFERENCE_FRAME/profile['afterglow_time'])
    tail = min(.992, max(sk, 1e-5)**.65)
    keep = sk+(tail-sk)*power_law*.45/(1+2*slow)
    return max(0., fast*fk-UNIT), max(0., slow*keep+fast*(1-fk)*cascade-UNIT)


class ContinuousDecayTests(unittest.TestCase):
    LONG = dict(DEFAULT_CUSTOM_PROFILE, flash_time=.5, afterglow_time=5.)
    TIERS = ((QUALITY_LOW, 0., 0.), (QUALITY_MEDIUM, 0., 0.),
             (QUALITY_HIGH, POWER_LAW, P7_CASCADE), (QUALITY_ULTRA, POWER_LAW, P7_CASCADE))
    RATES = {'60': [REFERENCE_FRAME], '30': [1/30], '144': [1/144], '240': [1/240],
             'irregular': [1/90, 1/165, 1/110, 1/144, 1/48, .0213, 1/300]}

    def test_dim_pixels_reach_black_near_the_reference_time(self):
        for tier, power_law, cascade in self.TIERS:
            for rate, intervals in self.RATES.items():
                with self.subTest(tier=tier, rate=rate):
                    fast, slow = 30*UNIT, 100*UNIT
                    extinction = np.zeros(PIXELS.shape)
                    elapsed = 0.
                    for frame in range(1, 1001):
                        dt = intervals[(frame-1) % len(intervals)]
                        elapsed += dt
                        u = phosphor_uniforms(self.LONG, dt, 1.)
                        fast, slow = accumulate_step(fast, slow, u, frame, power_law=power_law, cascade=cascade)
                        extinction[(extinction == 0) & (fast == 0) & (slow == 0)] = elapsed
                        if not np.any(fast) and not np.any(slow):
                            break
                    self.assertTrue(np.all(extinction > 0))
                    if rate == '60':
                        reference = extinction.mean()
                    self.assertAlmostEqual(extinction.mean(), reference, delta=.05)
                    self.assertLess(extinction.max(), reference+.5)

    def test_presets_reach_black_at_120_hz_as_at_60_hz(self):
        # HF3 (b12-02): P7 at 120 Hz looked black six times sooner on the Mac. The cause was
        # the measurement; this keeps the packed decay itself honest at a ProMotion rate.
        profiles = (('P31 green', preset_profile('P31 green', '#00ff00'), 0.),
                    (P7, preset_profile(P7, '#00ff00'), P7_CASCADE),
                    ('default', DEFAULT_CUSTOM_PROFILE, 0.))
        for name, profile, cascade in profiles:
            for tier, power_law, tier_cascade in self.TIERS:
                for start in (63., 4., 40*UNIT):
                    with self.subTest(name=name, tier=tier, start=start):
                        black = {}
                        for rate in (60, 120):
                            u = phosphor_uniforms(profile, 1/rate, 1.)
                            fast = slow = start
                            extinction = np.zeros(PIXELS.shape)
                            for frame in range(1, 30*rate):
                                fast, slow = accumulate_step(fast, slow, u, frame, power_law=power_law,
                                                             cascade=cascade and tier_cascade)
                                extinction[(extinction == 0) & (fast == 0) & (slow == 0)] = frame/rate
                                if not np.any(fast) and not np.any(slow):
                                    break
                            self.assertTrue(np.all(extinction > 0))
                            black[rate] = extinction.mean()
                        self.assertLessEqual(abs(black[120]/black[60]-1), .1, black)

    def test_mean_packed_energy_tracks_the_60_hz_curve(self):
        for tier, power_law, cascade in self.TIERS:
            for rate, intervals in self.RATES.items():
                with self.subTest(tier=tier, rate=rate):
                    fast = ref_fast = 2.
                    slow = ref_slow = 1.
                    frame = 0
                    elapsed = 0.
                    for checkpoint in range(1, 9):
                        for _ in range(15):
                            ref_fast, ref_slow = reference_frame(ref_fast, ref_slow, self.LONG, power_law, cascade)
                        while elapsed < checkpoint*.25-1e-12:
                            dt = min(intervals[frame % len(intervals)], checkpoint*.25-elapsed)
                            elapsed += dt
                            frame += 1
                            u = phosphor_uniforms(self.LONG, dt, 1.)
                            fast, slow = accumulate_step(fast, slow, u, frame, power_law=power_law, cascade=cascade)
                        np.testing.assert_allclose([fast.mean(), slow.mean()], [ref_fast, ref_slow], atol=1.5*UNIT, rtol=.002)

    def test_steady_trace_has_no_reference_clock_strobe(self):
        for name in ('P31 green', P7):
            profile = preset_profile(name, '#00ff00')
            for rate in (60, 144, 240):
                with self.subTest(name=name, rate=rate):
                    dt = 1/rate
                    u = phosphor_uniforms(profile, dt, 1.)
                    fast = slow = 0.
                    means = []
                    warmup = math.ceil(12*profile['afterglow_time']*rate)
                    for frame in range(1, warmup+rate+1):
                        fast, slow = accumulate_step(fast, slow, u, frame, 12*dt, power_law=POWER_LAW,
                                                     soft_sat=1., cascade=P7_CASCADE if name == P7 else 0.)
                        if frame > warmup:
                            means.append((fast.mean(), slow.mean()))
                    swing = np.ptp(means, axis=0)/np.mean(means, axis=0)
                    self.assertTrue(np.all(swing < .001), swing)

    def test_zero_elapsed_and_one_second_stall(self):
        for tier, power_law, cascade in self.TIERS:
            start = (3000*UNIT, 1500*UNIT)
            u = phosphor_uniforms(self.LONG, 0., 1.)
            self.assertEqual((u['fastKeep'], u['slowKeep'], u['tailKeep'], u['stepScale']), (1., 1., 1., 0.))
            self.assertEqual(accumulate_step(*start, u, 42, deposit=1.), start)
            ref = start
            for _ in range(60):
                ref = reference_frame(*ref, self.LONG, power_law, cascade)
            u = phosphor_uniforms(self.LONG, 1., 1.)
            result = accumulate_step(*start, u, 42, power_law=power_law, cascade=cascade)
            # The lumped STEP loss differs from 60 losses that each decay further.
            np.testing.assert_allclose([v.mean() for v in result], ref, atol=.04, rtol=.01)

    def test_live_sample_window_and_decay_interval_are_independent(self):
        points = np.array([(0., 0.), (10., 0.)])
        scope = SimpleNamespace(width=lambda: 720., height=lambda: 720., screen_points=lambda: points)
        layer = Mock()
        host = SimpleNamespace(scope=scope, view=SimpleNamespace(devicePixelRatio=lambda: 1.), phosphor=layer)
        prefs = dict(DEFAULT_PREFERENCES, phosphor=PHOSPHOR_PALETTE, trace_interpolation='Off')
        step_display(host, prefs, points, 1, .25, decay_elapsed=1.)
        u = layer.step.call_args.args[1]
        self.assertEqual(u['stepScale'], 60.)
        tau = PHOSPHORS[PHOSPHOR_PALETTE]['slow']
        self.assertAlmostEqual(u['slowKeep'], math.exp(-1/tau))
        self.assertEqual(u['slowGain'], frame_gain(.25, tau))
        self.assertEqual(u['idleStepScale'], 45.)

        # The short P7 flash transfers early in the stall. Its contribution has
        # already faded with the slow channel by the time playback resumes.
        profile = preset_profile(P7, '#00ff00')
        u = phosphor_uniforms(profile, .25, 1., decay_elapsed=1.)
        start = (3000*UNIT, 1500*UNIT)
        ref = start
        for _ in range(60):
            ref = reference_frame(*ref, profile, POWER_LAW, P7_CASCADE)
        result = accumulate_step(*start, u, 42, power_law=POWER_LAW, cascade=P7_CASCADE)
        np.testing.assert_allclose([v.mean() for v in result], ref, atol=.035)

        # Even after a very long pause, only the sample window's STEP loss can
        # consume its new deposit. All previous energy has faded.
        u = phosphor_uniforms(profile, .25, 1., decay_elapsed=1e12)
        self.assertTrue(all(math.isfinite(u[key]) for key in ('stepScale', 'idleStepScale', 'cascadeWeight')))
        result = accumulate_step(63., 63., u, 4092, deposit=1., power_law=POWER_LAW, cascade=P7_CASCADE)
        for channel, gain in zip(result, ('fastGain', 'slowGain')):
            np.testing.assert_allclose(channel, u[gain]-15*UNIT, atol=UNIT)


class PresetTests(unittest.TestCase):

    def test_effective_afterglow_matches_reference_at_monitor_and_export_rates(self):
        for profile in (preset_profile(P7, '#000000'), dict(DEFAULT_CUSTOM_PROFILE, afterglow_time=3.)):
            ref_keep = math.exp(-REFERENCE_FRAME/profile['afterglow_time'])
            ref_tail = min(.992, max(ref_keep, 1e-5)**.65)
            reference = 2.
            for _ in range(60):
                weight = .35*.45/(1+2*reference)
                reference = reference*((1-weight)*ref_keep + weight*ref_tail) - 64/65025
            for hz in (30, 60, 144, 240):
                u = phosphor_uniforms(profile, 1/hz, 1.)
                slow = 2.
                for _ in range(hz):
                    _, slow = _decay_step(0., slow, u['fastKeep'], u['slowKeep'], u['tailKeep'], 0., u['stepScale'])
                tau = -1/math.log(slow/2.)
                expected = -1/math.log(reference/2.)
                self.assertAlmostEqual(tau, expected, delta=expected*(1e-12 if hz == 60 else .001))

    def test_preview_tone_and_energy_match_each_quality(self):
        profile = preset_profile(P7, '#000000')
        times = np.array([0., 1/60, 2/60])
        intensity = 5.
        exposure = intensity*1.2
        for quality in (QUALITY_LOW, QUALITY_MEDIUM, QUALITY_HIGH, QUALITY_ULTRA):
            linear = quality in (QUALITY_HIGH, QUALITY_ULTRA)
            flash, glow, light = decay_preview(profile, intensity, times, quality, P7)
            fast = slow = .5
            for i in range(len(times)):
                f = 1-math.exp(-fast*exposure)
                s = 1-math.exp(-slow*exposure*profile['afterglow_level'])
                hot = 1-math.exp(-(fast+slow*profile['afterglow_level'])*exposure*.08)
                gamma = 2.2 if linear else 1.
                rgb = ((f*np.array(hex_color(profile['flash_color'])))**gamma
                       + (s*np.array(hex_color(profile['afterglow_color'])))**gamma)
                np.testing.assert_allclose(light[i], np.clip(rgb+(1-rgb)*.7*hot**2, 0., 1.)**(1/gamma))
                np.testing.assert_allclose((flash[i], glow[i]), (f, s))
                fast, slow = reference_frame(fast, slow, profile, POWER_LAW if linear else 0.,
                                             P7_CASCADE if linear else 0.)
            _, handle, _ = decay_preview(profile, intensity, [profile['afterglow_time']], quality, P7)
            self.assertAlmostEqual(afterglow_level_at(profile, intensity, handle[0], quality, P7),
                                   profile['afterglow_level'])
            bright = dict(profile, afterglow_level=.9)
            _, handle, _ = decay_preview(bright, 64., [bright['afterglow_time']], quality, P7)
            self.assertAlmostEqual(afterglow_level_at(bright, 64., handle[0], quality, P7), .9)

    def test_decay_is_exponential_and_frame_rate_independent(self):
        profile = preset_profile('P7 blue / long yellow', '#00ff00')
        single = phosphor_uniforms(profile, .032, 1.)
        double = phosphor_uniforms(profile, .016, 1.)
        self.assertAlmostEqual(single['slowKeep'], double['slowKeep']**2)
        self.assertEqual(phosphor_uniforms(profile, 0., 1.)['fastKeep'], 1.)
        self.assertLess(single['fastKeep'], single['slowKeep'])

    def test_presets_keep_their_display_uniforms(self):
        # Before profiles, uniforms came straight from the preset tables.
        for name, preset in PHOSPHORS.items():
            if not preset:
                continue
            u = phosphor_uniforms(phosphor_profile(name, '#ff8000', DEFAULT_CUSTOM_PROFILE), .016, 2.)
            self.assertAlmostEqual(u['slowKeep'], math.exp(-.016/preset['slow']))
            self.assertAlmostEqual(u['afterglowGain'], preset['slow_gain']*min(1., .05/preset['slow']))
            np.testing.assert_allclose(u['fastColor'], preset.get('fast_color', (1., 128/255, 0.)), atol=1/255)
            np.testing.assert_allclose(u['slowColor'], preset.get('slow_color', (1., 128/255, 0.)), atol=1/255)
            self.assertEqual(u['exposure'], 2*phosphor_uniforms(phosphor_profile(name, '#ff8000', None), .016, 1.)['exposure'])
        self.assertIsNone(phosphor_profile(PHOSPHOR_OFF, '#ff8000', DEFAULT_CUSTOM_PROFILE))

    def test_palette_preset_follows_palette_only(self):
        profile = phosphor_profile(PHOSPHOR_PALETTE, '#ff8000', DEFAULT_CUSTOM_PROFILE)
        self.assertEqual((profile['flash_color'], profile['afterglow_color']), ('#ff8000', '#ff8000'))
        self.assertEqual(profile['afterglow_time'], PHOSPHORS[PHOSPHOR_PALETTE]['slow'])

    def test_custom_profile_is_used_and_validated(self):
        custom = dict(DEFAULT_CUSTOM_PROFILE, afterglow_time=2., flash_color='#FF0000')
        profile = phosphor_profile(PHOSPHOR_CUSTOM, '#00ff00', custom)
        self.assertEqual(profile['flash_color'], '#ff0000')
        u = phosphor_uniforms(profile, .1, 1.)
        self.assertAlmostEqual(u['slowKeep'], math.exp(-.05))
        self.assertEqual(u['fastColor'], (1., 0., 0.))
        for bad in (dict(custom, afterglow_time=0.), dict(custom, afterglow_level=1.5), dict(custom, flash_color='red'),
                    dict(custom, afterglow_time=float('nan')), {k: v for k, v in custom.items() if k != 'flash_time'}, None):
            with self.assertRaises(ValueError):
                validated_profile(bad)

    def test_preview_removes_step_like_the_packed_display_on_every_tier(self):
        # B2 #7: a 5 s afterglow from energy .5 is nearly black at 5 s (black by 6 s), not .5/e.
        profile = dict(DEFAULT_CUSTOM_PROFILE, flash_time=.05, afterglow_time=5.)
        u = phosphor_uniforms(profile, REFERENCE_FRAME, 1.)
        intensity = 5.
        exposure = 1.2*intensity*profile['afterglow_level']
        for tier, power_law in ((QUALITY_LOW, 0.), (QUALITY_MEDIUM, 0.), (QUALITY_HIGH, POWER_LAW), (QUALITY_ULTRA, POWER_LAW)):
            with self.subTest(tier=tier):
                fast, slow = .5, .5
                mirrored = {}
                for tick in range(1, 361):
                    fast, slow = accumulate_step(fast, slow, u, tick, power_law=power_law)
                    mirrored[tick] = slow.mean()
                times = [3., 4., 4.5, 6.]
                _, afterglow, _ = decay_preview(profile, intensity, times, tier)
                for t, light in zip(times, afterglow):
                    energy = -math.log1p(-light)/exposure
                    self.assertAlmostEqual(energy, mirrored[round(t*60)], delta=4*UNIT, msg=t)
                self.assertGreater(afterglow[2], 0.)
                self.assertEqual(afterglow[3], 0.)
                if tier in (QUALITY_LOW, QUALITY_MEDIUM):
                    # The old pure exponential was still at .5/e at the decay time.
                    _, at_decay, _ = decay_preview(profile, intensity, [5.], tier)
                    self.assertLess(at_decay[0], (1-math.exp(-.5/math.e*exposure))/4)
                self.assertEqual(mirrored[360], 0.)

    def test_decay_preview_matches_the_display_and_fades_between_colours(self):
        profile = preset_profile('P7 blue / long yellow', '#000000')
        times = np.array([.001, .02, .2, 2.])
        flash, afterglow, light = decay_preview(profile, 5., times, QUALITY_MEDIUM)
        # Non-increasing: STEP takes the flash, then the afterglow, to black.
        self.assertTrue(np.all(np.diff(flash) <= 0) and np.all(np.diff(afterglow) <= 0))
        self.assertTrue(flash[0] > flash[1] and afterglow[0] > afterglow[1] > afterglow[2])
        self.assertTrue(np.all(light <= 1) and np.all(light >= 0))
        # Blue flash first, yellow afterglow later.
        self.assertGreater(light[0, 2], light[0, 0])
        self.assertGreater(light[2, 0], light[2, 2])
        # Dragging the afterglow point inverts the afterglow curve at its decay time.
        _, at_decay, _ = decay_preview(profile, 5., [profile['afterglow_time']])
        self.assertAlmostEqual(afterglow_level_at(profile, 5., at_decay[0]), profile['afterglow_level'])
        self.assertEqual(afterglow_level_at(profile, 5., 2.), 1.)
        self.assertEqual(afterglow_level_at(profile, 5., -1.), 0.)

    def test_every_preset_has_ordered_decay(self):
        for name, preset in PHOSPHORS.items():
            if preset:
                self.assertLess(preset['fast'], preset['slow'], name)

    def test_gaussian_width_follows_thickness_and_stays_bounded(self):
        core, sigma = gaussian_beam(3., 2.)
        self.assertEqual(core, 1.)
        # The blur and the core's own width together give the requested width.
        self.assertAlmostEqual(math.sqrt(sigma**2+(core*2)**2/12)*2*math.sqrt(2*math.log(2)), 6.)
        self.assertEqual(gaussian_beam(.5, 1.)[1], MIN_SIGMA)
        # The shader's tap count assumes the blur never exceeds MAX_SIGMA.
        self.assertTrue(MAX_SIGMA-.1 < gaussian_beam(100., 2.)[1] <= MAX_SIGMA)

    def test_hard_profile_bypasses_blur(self):
        self.assertEqual(beam_uniforms(BEAM_HARD, 3., 2., 700, 700), dict(gaussian=False, depositGain=1.))
        blurred = beam_uniforms(BEAM_GAUSSIAN, 3., 2., 500, 250)
        self.assertTrue(blurred['gaussian'])
        self.assertEqual((blurred['texelX'], blurred['texelY']), ((.001, 0.), (0., .002)))

    def test_gaussian_energy_matches_at_any_speed_and_brightness(self):
        def energy(vertices):
            t = np.stack((vertices['x'], vertices['y']), 1).reshape(-1, 3, 2).astype(float)
            area = np.abs((t[:, 1, 0]-t[:, 0, 0])*(t[:, 2, 1]-t[:, 0, 1])-(t[:, 1, 1]-t[:, 0, 1])*(t[:, 2, 0]-t[:, 0, 0]))/2
            return float((area*vertices['r'].reshape(-1, 3)[:, 0]).sum())
        for strength in (0., .5, 1.):
            for thickness in (1., 3., 6.):
                core, _ = gaussian_beam(thickness, 2., strength)
                self.assertLessEqual(core, thickness)
                for step in (.3, 2., 10.):
                    path = np.column_stack((np.arange(60)*step, np.zeros(60)))
                    hard = energy(stroke_deposit(path, thickness, 1., strength))
                    gaussian = energy(stroke_deposit(path, core, 1., strength, None, thickness))
                    with self.subTest(strength=strength, thickness=thickness, step=step):
                        self.assertAlmostEqual(gaussian/hard, 1., delta=.02)

    def test_gaussian_core_widens_instead_of_clipping(self):
        core, _ = gaussian_beam(6., 2., 0.)
        self.assertGreater(core, 1.)
        level = int(stroke_deposit([(0., 0.), (.1, 0.), (.2, 0.)], core, 1., 0., None, 6.)['r'].max())
        # Fits in 8 bits with no energy lost: level times width equals Hard edge's.
        self.assertLessEqual(level, 255)
        self.assertAlmostEqual(level*core/(ENERGY_SCALE*6.), 1., delta=.01)

    def test_gaussian_keeps_hard_edge_total_energy(self):
        """Hard stroke energy across the beam equals the thin core's after a normalized blur."""
        self.assertEqual(beam_uniforms(BEAM_GAUSSIAN, 3., 1., 500, 500)['depositGain'], 1.)
        path = [(0., 0.), (.7, 0.), (1.4, 0.)]
        for thickness in (2., 3., 6.):
            core, sigma = gaussian_beam(thickness, 1.)
            hard = int(stroke_deposit(path, thickness, 1., 1.)['r'][0])*thickness
            gaussian = int(stroke_deposit(path, core, 1., 1.)['r'][0])*core
            self.assertAlmostEqual(gaussian/hard, 1., delta=.03)
            # A normalized blur spreads that energy: the peak sits under Hard edge's, lowest
            # for thin traces where sigma is held at its 1 px minimum.
            peak = gaussian/(sigma*math.sqrt(2*math.pi))/(hard/thickness)
            self.assertTrue(.75 < peak < 1., (thickness, peak))

    def test_bloom_is_off_without_glow(self):
        for args in ((False, 1, 12, 1), (True, 1, 0, 1), (True, 1, 12, 0)):
            uniforms = bloom_uniforms(*args, 2., 800, 600)
            self.assertFalse(uniforms['bloomOn'], args)
            self.assertEqual(uniforms['bloomGain'], 0.)
        self.assertFalse(bloom_uniforms(True, 1, 12, 1, 2., 0, 600)['bloomOn'])

    def test_bloom_downsamples_so_wide_glow_stays_cheap(self):
        previous = 0
        for size in (1, 3, 6, 12, 24):
            uniforms = bloom_uniforms(True, 1, size, 1, 2., 1000, 700)
            factor = uniforms['bloomFactor']
            self.assertGreaterEqual(factor, previous)
            previous = factor
            # The low-resolution blur radius stays within the shader's 32 taps.
            self.assertLessEqual(3*uniforms['bloomSigma'], 32, size)
            width, height = uniforms['bloomSize']
            self.assertEqual((width, height), (math.ceil(2000/factor), math.ceil(1400/factor)))
            self.assertAlmostEqual(uniforms['bloomTexelX'][0], 1/width)
            self.assertAlmostEqual(uniforms['energyTexel'][1], 1/1400)
        self.assertEqual(bloom_uniforms(True, 1, 24, 1, 2., 1000, 700)['bloomFactor'], 8.)
        self.assertEqual(bloom_uniforms(True, 1, 3, 1, 1., 1000, 700)['bloomFactor'], 1.)

    def test_bloom_peak_follows_intensity_not_size(self):
        def peak(thickness, size, intensity, ratio):
            u = bloom_uniforms(True, thickness, size, intensity, ratio, 1000, 700)
            # A line of unit energy and physical width t, blurred by the full-resolution sigma.
            sigma = u['bloomSigma']*u['bloomFactor']
            return u['bloomGain']*thickness*ratio/(math.sqrt(2*math.pi)*sigma)
        for thickness in (.5, 1, 4):
            for size in (2, 9, 24):
                for ratio in (1., 2.):
                    self.assertAlmostEqual(peak(thickness, size, 1, ratio), BLOOM_PEAK)
        self.assertAlmostEqual(peak(1, 12, 2.5, 2.), 2.5*BLOOM_PEAK)

    def test_compiled_shaders_are_present_and_current(self):
        folder = ASSETS_DIR/'shaders'
        for name in ('phosphor_accumulate.frag', 'phosphor_blur.frag', 'phosphor_display.frag',
                     'phosphor_bloom_down.frag', 'phosphor_bloom_blur.frag'):
            self.assertGreater((folder/f'{name}.qsb').stat().st_size, 0)

    def test_beam_profile_defaults_gaussian_and_rejects_unknown(self):
        self.assertEqual(DEFAULT_PREFERENCES['beam_profile'], BEAM_GAUSSIAN)
        old = {key: value for key, value in DEFAULT_PREFERENCES.items() if key != 'beam_profile'}
        self.assertEqual(validated_preferences(old)['beam_profile'], BEAM_GAUSSIAN)
        chosen = dict(DEFAULT_PREFERENCES, beam_profile=BEAM_HARD)
        self.assertEqual(validated_preferences(chosen), chosen)
        with self.assertRaises(ValueError):
            validated_preferences(dict(DEFAULT_PREFERENCES, beam_profile='Soft'))

    def test_grid_toggle_and_brightness_range_preferences(self):
        self.assertTrue(DEFAULT_PREFERENCES['show_grid'])
        old = {key: value for key, value in DEFAULT_PREFERENCES.items() if key != 'show_grid'}
        self.assertTrue(validated_preferences(old)['show_grid'])
        hidden = dict(DEFAULT_PREFERENCES, show_grid=False)
        self.assertEqual(validated_preferences(hidden), hidden)
        self.assertEqual(validated_preferences(dict(DEFAULT_PREFERENCES, beam_intensity=64.))['beam_intensity'], 64.)
        for bad in (dict(DEFAULT_PREFERENCES, show_grid=1), dict(DEFAULT_PREFERENCES, beam_intensity=64.5)):
            with self.assertRaises(ValueError):
                validated_preferences(bad)

    def test_preferences_keep_custom_profile_and_fill_it_in_for_old_files(self):
        saved = dict(DEFAULT_PREFERENCES, phosphor=PHOSPHOR_CUSTOM, phosphor_custom=dict(DEFAULT_CUSTOM_PROFILE, afterglow_level=.5))
        self.assertEqual(validated_preferences(saved), saved)
        old = {key: value for key, value in DEFAULT_PREFERENCES.items() if key != 'phosphor_custom'}
        self.assertEqual(validated_preferences(old)['phosphor_custom'], DEFAULT_CUSTOM_PROFILE)
        with self.assertRaises(ValueError):
            validated_preferences(dict(saved, phosphor_custom=dict(DEFAULT_CUSTOM_PROFILE, flash_time=9.)))

    def test_preferences_default_on_keep_saved_off_and_reject_unknown(self):
        self.assertEqual(DEFAULT_PREFERENCES['phosphor'], 'P31 green')
        saved_palette = dict(DEFAULT_PREFERENCES, phosphor=PHOSPHOR_PALETTE)
        self.assertEqual(validated_preferences(saved_palette), saved_palette)
        saved_off = dict(DEFAULT_PREFERENCES, phosphor=PHOSPHOR_OFF)
        self.assertEqual(validated_preferences(saved_off), saved_off)
        old = {key: value for key, value in DEFAULT_PREFERENCES.items() if key not in ('phosphor', 'beam_intensity', 'beam_brightness')}
        self.assertEqual(validated_preferences(old), DEFAULT_PREFERENCES)
        chosen = dict(DEFAULT_PREFERENCES, phosphor='P31 green')
        self.assertEqual(validated_preferences(chosen), chosen)
        for invalid in ('Unknown', 3, None):
            with self.assertRaises(ValueError):
                validated_preferences(dict(DEFAULT_PREFERENCES, phosphor=invalid))


class DisplayChainTests(unittest.TestCase):
    def test_reference_frame_is_exact_and_zero_keeps_legacy_step(self):
        for tau in (.001, .008, .015, .02, .05, .12, .7, 5.):
            self.assertEqual(frame_gain(REFERENCE_FRAME, tau), 1.)
            self.assertEqual(frame_gain(0., tau), 1.)
            self.assertEqual(frame_gain(-1., tau), 1.)
        for name, preset in PHOSPHORS.items():
            if preset is None: continue
            profile = preset_profile(name, '#00ff00')
            for elapsed in (REFERENCE_FRAME, 0.):
                u = phosphor_uniforms(profile, elapsed, 1.)
                for key in ('fastGain', 'slowGain', 'shimmerScale'):
                    self.assertEqual(u[key], 1., (name, elapsed, key))
                # One reference frame of decay at 60 Hz; none (and no STEP) for no time.
                self.assertEqual(u['stepScale'], elapsed/REFERENCE_FRAME)

    def test_display_rate_preferences_default_round_trip_and_validation(self):
        old = {k: v for k, v in DEFAULT_PREFERENCES.items() if k != 'display_rate'}
        self.assertEqual(validated_preferences(old)['display_rate'], 'Match monitor')
        for rate in ('Match monitor', '60 Hz'):
            chosen = dict(DEFAULT_PREFERENCES, display_rate=rate)
            self.assertEqual(validated_preferences(chosen), chosen)
        for rate in ('144 Hz', None, 60, []):
            with self.assertRaises(ValueError):
                validated_preferences(dict(DEFAULT_PREFERENCES, display_rate=rate))

    def test_integrated_light_across_refresh_rates(self):
        """Post-deposit sample-and-hold light, including the shader's tail floor.

        Deliberately tests light rather than only energy: the exponential tone map
        can expose limits of the analytical energy correction on single passes.
        """
        intervals = {'60': [REFERENCE_FRAME], '120': [1/120], '144': [1/144],
                     '240': [1/240], 'jitter': [1/90, 1/165, 1/110, 1/144]}

        def integrate(profile, intensity, sequence, single):
            fast = slow = 0.
            total = np.zeros(3)
            colors = np.array([profile['flash_color'], profile['afterglow_color']])
            colors = np.array([[int(c[j:j+2], 16)/255 for j in (1, 3, 5)] for c in colors])
            elapsed = 0.; index = 0
            while elapsed < .5-1e-12:
                dt = min(sequence[index % len(sequence)], .5-elapsed)
                u = phosphor_uniforms(profile, dt, intensity)
                deposit = (.5 if index == 0 else 0.) if single else 3.*dt
                fast, slow = accumulate_step(fast, slow, u, index+1, deposit)
                weighted = np.stack((fast, slow*u['afterglowGain']), axis=-1)
                light = (1-np.exp(-weighted*u['exposure'])) @ colors
                hot = 1-np.exp(-weighted.sum(axis=-1, keepdims=True)*u['exposure']*.08)
                light = np.minimum(light+(1-light)*(.7*hot*hot), 1.)
                total += light.mean(axis=(0, 1))*dt
                elapsed += dt; index += 1
            return total.sum()

        for name, preset in PHOSPHORS.items():
            if preset is None: continue
            profile = preset_profile(name, '#00ff00')
            for intensity in (1., 5.):
                for single in (False, True):
                    reference = integrate(profile, intensity, intervals['60'], single)
                    for rate, sequence in intervals.items():
                        with self.subTest(profile=name, intensity=intensity, single=single, rate=rate):
                            value = integrate(profile, intensity, sequence, single)
                            # A single pass on irregular frames gets its gain from one frame's
                            # length while the following frames differ: about 4% on VRR.
                            tolerance = .05 if single and rate == 'jitter' else .03
                            self.assertAlmostEqual(value/reference, 1., delta=tolerance)

    def test_feedback_never_uses_a_recursive_layer(self):
        # Resizing a recursive ShaderEffectSource crashes Qt 6.10.3 on Direct3D 11.
        source = (PACKAGE_DIR/'display'/'qt_phosphor.py').read_text(encoding='utf-8')
        self.assertNotIn('recursive: true', source)
        self.assertIn('energyCopy.scheduleUpdate()', source)


if __name__ == '__main__':
    unittest.main()
