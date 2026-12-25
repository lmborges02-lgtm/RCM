import json
from pathlib import Path
import tempfile
import unittest

from session_center import load_profiles, new_profile, save_profiles


class ProfileTests(unittest.TestCase):
    def test_defaults(self):
        console = new_profile()
        client = new_profile('client')
        self.assertEqual(console['kind'], 'console')
        self.assertEqual(client['kind'], 'client')
        self.assertTrue(client['minimize_background'])
        self.assertNotEqual(console['id'], client['id'])

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session-profiles.json'
            self.assertEqual(load_profiles(path), [])
            profiles = [new_profile(), new_profile('client')]
            save_profiles(path, profiles)
            self.assertEqual(load_profiles(path), profiles)

    def test_invalid_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'session-profiles.json'
            path.write_text('{"invalid": true}', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_profiles(path)
            self.assertEqual(json.loads(path.read_text()), {'invalid': True})


if __name__ == '__main__':
    unittest.main()
