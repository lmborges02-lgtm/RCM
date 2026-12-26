import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from session_monitor import ConsoleStream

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

    def test_plugin_memory_profiler_is_opt_in(self):
        perl = shutil.which('perl')
        check = subprocess.run([perl, '-MWin32::API', '-MConfig', '-e',
                                'exit($Config{ptrsize} == 4 ? 0 : 1)'],
                               capture_output=True, timeout=10)
        if check.returncode: self.skipTest('Requer Perl de 32 bits com Win32::API')
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory)
            (stub / 'Interface.pm').write_text('package Interface; 1;\n', encoding='ascii')
            (stub / 'I18N.pm').write_text(
                'package I18N; use Exporter "import"; our @EXPORT_OK = qw(UTF8ToString); '
                'sub UTF8ToString { $_[0] } 1;\n', encoding='ascii')
            (stub / 'Plugins.pm').write_text(
                'package Plugins; sub load { my $x = "x" x 2000000; push @keep, $x; 1 } 1;\n',
                encoding='ascii')
            code = ('my $c=Interface::Console::ROMonitor->new; Plugins::load("example.pl"); '
                    '$c->emit_status;')
            result = subprocess.run([perl, '-I', str(ROOT / 'perl-lib'), '-I', directory,
                                     '-MInterface::Console::ROMonitor', '-e', code],
                                    input=b'', capture_output=True, timeout=15,
                                    env={**os.environ, 'RO_MONITOR_STATUS': '1',
                                         'RO_MONITOR_DIAGNOSTICS': '1',
                                         'RO_MONITOR_PROFILE_PLUGINS': '1'})
            self.assertEqual(result.returncode, 0, result.stderr)
            _, reports = ConsoleStream().feed(result.stdout.decode('utf-8'))
            self.assertEqual(reports[0]['plugin_profile_unavailable'], 0, result.stderr)
            self.assertGreater(reports[0]['plugin_memory']['example.pl'], 0)

    def test_status_is_framed_and_tracks_console_activity(self):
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
                'package I18N; use Exporter "import"; our @EXPORT_OK = qw(UTF8ToString); '
                'sub UTF8ToString { $_[0] } 1;\n', encoding='ascii')
            code = (
                'sub FakeNet::getState { 5 } sub Network::IN_GAME { 5 } '
                '$main::state=6; $Globals::net=bless {}, "FakeNet"; '
                'my $c=Interface::Console::ROMonitor->new; $c->emit_status; '
                '$c->writeOutput("message", "hello", ""); '
                '$c->writeOutput("error", "oops", ""); '
                '$c->{next_status}=0; $c->emit_status;'
            )
            result = subprocess.run(
                [perl, '-I', str(ROOT / 'perl-lib'), '-I', directory,
                 '-MInterface::Console::ROMonitor', '-e', code],
                input=b'', capture_output=True, timeout=15,
                env={**os.environ, 'RO_MONITOR_STATUS': '1'})
            self.assertEqual(result.returncode, 0, result.stderr)
            visible, reports = ConsoleStream().feed(result.stdout.decode('utf-8'))
            self.assertEqual(visible, 'hellooops')
            self.assertEqual([(r['phase'], r['state'], r['sequence'], r['activity'], r['errors'])
                              for r in reports],
                             [('ready', 'online', 1, 0, 0), ('ready', 'online', 2, 1, 1)])

if __name__ == '__main__':
    unittest.main()
