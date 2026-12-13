"""Full-screen Appearance edits and cursor visibility without a native editor."""
import unittest

from phosphor.editor.fullscreen_bar import BAR_KEYS, PROFILE_KEYS, MORE_KEYS, BAR_QML, bar_state, edited_preferences, driven_controls
from phosphor.display.glow_trail import VISUAL_RANGES
from phosphor.display.phosphor import PHOSPHOR_CUSTOM, PROFILE_RANGES
from phosphor.storage.app_files import DEFAULT_PREFERENCES, validated_preferences


class FullscreenPreferencesTests(unittest.TestCase):
    def test_beam_state_values_labels_and_refused_edits(self):
        beam = {'beam_intensity': (3.5, 'project'), 'flash_color': ('#123456', 'scene'),
                'afterglow_color': ('#abcdef', 'project'), 'afterglow_time': (.75, 'scene')}
        before = dict(DEFAULT_PREFERENCES)
        state = bar_state(before, beam)
        self.assertEqual(state['automated'], {'beam_intensity': 'Automated', 'flash_color': 'Set by scene',
                         'afterglow_color': 'Automated', 'afterglow_time': 'Set by scene'})
        self.assertIn('text: row.caption + (row.automation ? " · " + row.automation : "")', BAR_QML)
        self.assertIn('wrapMode: Text.WordWrap', BAR_QML)
        self.assertIn('height: Math.max(30, settingCaption.implicitHeight)', BAR_QML)
        for key, (value, _) in beam.items():
            self.assertEqual(state[key], value)
            with self.assertRaises(ValueError): edited_preferences(before, key, value, beam)
        self.assertEqual(edited_preferences(before, 'show_grid', False, beam)['show_grid'], False)
        self.assertEqual(before, DEFAULT_PREFERENCES)
        self.assertEqual(bar_state(before, {})['automated'], {})
        self.assertEqual(bar_state(before)['beam_intensity'], before['beam_intensity'])

    def test_plain_edits(self):
        for key, value in (('trace_thickness', 2.5), ('show_grid', False),
                           ('beam_profile', 'Gaussian'), ('crt_scanlines', True)):
            before = dict(DEFAULT_PREFERENCES)
            result = edited_preferences(before, key, value)
            self.assertEqual(result[key], value)
            self.assertEqual(before, DEFAULT_PREFERENCES)
            self.assertEqual(validated_preferences(result), result)

    def test_driven_line_trace_uses_display_units_and_restores(self):
        preferences = dict(DEFAULT_PREFERENCES, phosphor='Off (line trace)',
                           glow_intensity=1., beam_intensity=4.)
        beam = {'beam_intensity': (8., 'scene'), 'afterglow_time': (.75, 'project')}
        driven = driven_controls(preferences, beam)
        self.assertEqual(driven['glow_intensity'], (2., 'Set by scene'))
        self.assertEqual(driven['glow_decay'], (.75, 'Automated'))
        state = bar_state(preferences, beam)
        self.assertEqual(state['glow_intensity'], 2.)
        self.assertEqual(state['automated']['glow_decay'], 'Automated')
        for key in ('glow_intensity', 'glow_decay'):
            with self.assertRaises(ValueError): edited_preferences(preferences, key, 1., beam)
        self.assertEqual(driven_controls(preferences, {}), {})
        self.assertEqual(bar_state(preferences, {})['glow_intensity'], 1.)
        phosphor = dict(preferences, phosphor='P31 green')
        self.assertNotIn('glow_decay', driven_controls(phosphor, beam))
        self.assertNotIn('glow_intensity', driven_controls(phosphor, beam))

    def test_driven_glow_clamps_and_does_not_change_inputs(self):
        preferences = dict(DEFAULT_PREFERENCES, phosphor='Off (line trace)',
                           glow_intensity=10., beam_intensity=.1)
        before = dict(preferences)
        beam = {'beam_intensity': (64., 'project')}
        self.assertEqual(driven_controls(preferences, beam)['glow_intensity'],
                         (VISUAL_RANGES['glow_intensity'][1], 'Automated'))
        self.assertEqual(preferences, before)
        self.assertEqual(beam, {'beam_intensity': (64., 'project')})

    def test_profile_edits_materialize_preset(self):
        for key, value in (('flash_color', '#123456'), ('afterglow_color', '#abcdef'),
                           ('flash_time', .2), ('afterglow_time', .8)):
            before = dict(DEFAULT_PREFERENCES, phosphor='P31 green')
            expected = dict(bar_state(before)['profile']); expected[key] = value
            result = edited_preferences(before, key, value)
            self.assertEqual(result['phosphor'], PHOSPHOR_CUSTOM)
            self.assertEqual(result['phosphor_custom'], expected)
            self.assertEqual(validated_preferences(result), result)

    def test_clamps(self):
        for key, (low, high) in (VISUAL_RANGES | {k: PROFILE_RANGES[k] for k in PROFILE_KEYS if k in PROFILE_RANGES}).items():
            for number, expected in ((-100, low), (1000, high)):
                result = edited_preferences(DEFAULT_PREFERENCES, key, number)
                actual = result['phosphor_custom'][key] if key in PROFILE_KEYS else result[key]
                self.assertEqual(actual, expected)
                validated_preferences(result)

    def test_state_and_unknown(self):
        state = bar_state(DEFAULT_PREFERENCES)
        self.assertTrue(set(BAR_KEYS + PROFILE_KEYS + MORE_KEYS) <= state.keys())
        for key in ('beam_profile', 'phosphor', 'grid_style', 'graphics_quality', 'trace_interpolation'):
            self.assertIn(DEFAULT_PREFERENCES[key], state['choices'][key])
        with self.assertRaises(ValueError): edited_preferences(DEFAULT_PREFERENCES, 'audio', 1)

    def test_line_trace_uses_stored_custom(self):
        before = dict(DEFAULT_PREFERENCES, phosphor='Off (line trace)')
        result = edited_preferences(before, 'flash_time', .25)
        expected = dict(before['phosphor_custom'], flash_time=.25)
        self.assertEqual(result['phosphor_custom'], expected)
        self.assertEqual(result['phosphor'], PHOSPHOR_CUSTOM)
        validated_preferences(result)


class CursorHoldTests(unittest.TestCase):
    def test_visibility_and_hold(self):
        try:
            from PySide6.QtCore import QPoint
            from PySide6.QtWidgets import QApplication, QWidget
            from phosphor.editor.cursor_autohide import CursorAutoHide
        except ImportError:
            self.skipTest('Qt unavailable in core checks')
        app = QApplication.instance() or QApplication([])
        target = QWidget(); clock = [0.]; hold = [False]; changes = []
        hider = CursorAutoHide(lambda: (target,), clock=lambda: clock[0], position=lambda: QPoint(1, 1))
        hider.shown_changed.connect(changes.append)
        hider.holds.append(lambda: hold[0])
        hider.set_active(True)
        self.assertEqual(changes, [True])
        clock[0] = 3.1; hider.check()
        self.assertEqual(changes, [True, False])
        hold[0] = True; hider.check()
        clock[0] = 10.; hider.check()
        self.assertFalse(hider.hidden)
        hold[0] = False; clock[0] = 12.9; hider.check()
        self.assertFalse(hider.hidden)
        clock[0] = 13.1; hider.check()
        self.assertTrue(hider.hidden)
        hider.set_active(False); target.close()
        self.assertIsNotNone(app)


if __name__ == '__main__': unittest.main()
