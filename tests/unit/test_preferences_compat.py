from pathlib import Path
import tempfile
import unittest
from phosphor.storage.app_files import (DEFAULT_PREFERENCES, validated_preferences, atomic_json,
                                        read_preferences, keep_unreadable)
from phosphor.storage.signal_preferences import (DEFAULT_SIGNAL_PREFERENCES, validated_signal_preferences,
                                                 read_signal_preferences)


class PreferenceCompatTests(unittest.TestCase):
    def test_unknown_appearance_key_round_trips(self):
        value = validated_preferences(dict(DEFAULT_PREFERENCES, future_key={'a': 1}))
        self.assertEqual(value['future_key'], {'a': 1})
        self.assertEqual({key: value[key] for key in DEFAULT_PREFERENCES}, DEFAULT_PREFERENCES)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preferences.json'
            atomic_json(path, value)
            self.assertEqual(read_preferences(path), value)

    def test_missing_and_unknown_together(self):
        source = dict(DEFAULT_PREFERENCES, future_key={'a': 1})
        del source['graphics_quality']
        value = validated_preferences(source)
        self.assertEqual(value['graphics_quality'], DEFAULT_PREFERENCES['graphics_quality'])
        self.assertEqual(value['future_key'], {'a': 1})

    def test_bad_known_value_still_falls_back_or_raises(self):
        value = validated_preferences(dict(DEFAULT_PREFERENCES, future_key={'a': 1}, graphics_quality='Nope'))
        self.assertEqual(value['graphics_quality'], DEFAULT_PREFERENCES['graphics_quality'])
        self.assertEqual(value['future_key'], {'a': 1})
        with self.assertRaises(ValueError):
            validated_preferences(dict(DEFAULT_PREFERENCES, future_key={'a': 1}, grid_divisions=999))

    def test_extras_are_bounded(self):
        source = dict(DEFAULT_PREFERENCES)
        source.update({f'future_{index}': index for index in range(300)})
        value = validated_preferences(source)
        extras = {key: item for key, item in value.items() if key not in DEFAULT_PREFERENCES}
        self.assertLessEqual(len(extras), 256)
        self.assertEqual(set(extras), {f'future_{index}' for index in range(256)})

    def test_unknown_signal_key_round_trips(self):
        value = validated_signal_preferences(dict(DEFAULT_SIGNAL_PREFERENCES, future_key={'a': 1}))
        self.assertEqual(value['future_key'], {'a': 1})
        self.assertEqual({key: value[key] for key in DEFAULT_SIGNAL_PREFERENCES}, DEFAULT_SIGNAL_PREFERENCES)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'signal-preferences.json'
            atomic_json(path, value)
            self.assertEqual(read_signal_preferences(path), value)

    def test_keep_unreadable_copies_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preferences.json'
            path.write_bytes(b'not json')
            keep_unreadable(path)
            self.assertEqual(Path(str(path) + '.bad').read_bytes(), b'not json')
            self.assertTrue(path.exists())


if __name__ == '__main__':
    unittest.main()
