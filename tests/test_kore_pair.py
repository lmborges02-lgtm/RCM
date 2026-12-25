import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from session_center import kore_root, kore_command

class KorePairTests(unittest.TestCase):
    def test_profile_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'openkore.pl').touch()
            (root / 'profiles' / 'sample').mkdir(parents=True)
            with patch('session_center.shutil.which', return_value=r'C:\Strawberry\perl\bin\perl.exe'):
                argv, cwd, env = kore_command(str(root), 'sample')
            self.assertEqual(argv[1:], ['openkore.pl', '--profile=sample', '--interface=Console'])
            self.assertEqual(Path(cwd), root.resolve())
            self.assertIn('PATH', env)

    def test_reject_unknown_and_parent_profiles(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'openkore.pl').touch()
            (root / 'profiles').mkdir()
            for profile in ('missing', '..', '.'):
                with self.assertRaises(ValueError):
                    kore_command(str(root), profile)

if __name__ == '__main__':
    unittest.main()
