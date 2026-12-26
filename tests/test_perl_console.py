import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

@unittest.skipUnless(os.name == 'nt' and shutil.which('perl'), 'Requer Perl no Windows')
class PerlConsoleTests(unittest.TestCase):
    def test_utf8_layers_do_not_break_pipe_io(self):
        perl = shutil.which('perl')
        check = subprocess.run([perl, '-MWin32::API', '-MConfig', '-e',
                                'exit($Config{ptrsize} == 4 ? 0 : 1)'],
                               capture_output=True, timeout=10)
        if check.returncode:
            self.skipTest('Requer Perl de 32 bits com Win32::API')
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory)
            (stub / 'Interface.pm').write_text('package Interface; 1;\n', encoding='ascii')
            (stub / 'I18N.pm').write_text(
                'package I18N; use Exporter "import"; use Encode (); '
                'our @EXPORT_OK = qw(UTF8ToString); '
                'sub UTF8ToString { Encode::decode("UTF-8", $_[0]) } 1;\n',
                encoding='ascii')
            code = ('binmode STDIN, ":utf8"; binmode STDOUT, ":utf8"; '
                    'my $c = Interface::Console::ROMonitor->new; '
                    'binmode STDIN, ":utf8"; binmode STDOUT, ":utf8"; '
                    'for (1..2) { my $s = $c->getInput(-1); '
                    '$c->writeOutput("", $s . "\\n", ""); }')
            result = subprocess.run([perl, '-I', str(ROOT / 'perl-lib'), '-I', directory,
                                     '-MInterface::Console::ROMonitor', '-e', code],
                                    input='help\r\nação\r\n'.encode('utf-8'),
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'help\nação\n'.encode('utf-8'))

if __name__ == '__main__':
    unittest.main()
