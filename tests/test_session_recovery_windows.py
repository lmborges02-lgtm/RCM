import os
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from monitor import resolve, argv
from session_center import SessionCenter, new_profile
from session_monitor import ConsoleWatch, WatchConfig


@unittest.skipUnless(os.name == 'nt' and os.environ.get('RO_MONITOR_UI_TESTS') == '1',
                     'Teste de integração visual opcional para Windows')
class SessionRecoveryTests(unittest.TestCase):
    def test_keep_external_console_running_on_shutdown(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            stop = folder / 'stop'
            script = folder / 'console.py'
            script.write_text(
                "import pathlib,sys,time\n"
                "while not pathlib.Path(sys.argv[1]).exists():\n"
                " print('ativo', flush=True)\n"
                " time.sleep(.05)\n", encoding='utf-8')
            root = tk.Tk(); root.withdraw()
            center = SessionCenter(root, folder, resolve, argv, [])
            center.recovery_spacing = 0
            spawn = center.spawn_console
            center.spawn_console = lambda *a, **kw: spawn(*a, **kw, _hidden=True)
            proc = None
            try:
                profile = new_profile('console')
                self.assertTrue(center.launch_profile(profile, ([sys.executable, '-u', str(script), str(stop)],
                                                                 str(folder), os.environ.copy())))
                session = center.sessions[profile['id']]
                proc = session['proc']
                deadline = time.monotonic() + 8
                while not session.get('child_pid') and time.monotonic() < deadline:
                    root.update(); time.sleep(.01)
                self.assertTrue(session.get('child_pid'))
                with patch('session_center.messagebox.askyesnocancel', return_value=True):
                    self.assertTrue(center.shutdown())
                time.sleep(.3)
                self.assertIsNone(proc.poll())
                self.assertFalse(center.sessions)
            finally:
                stop.touch()
                if proc: proc.wait(timeout=8)
                center.closed = True
                root.destroy()

    def test_offline_preserves_processes_by_default_and_opt_in_restarts_only_client(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            client_script = folder / 'client.py'
            client_script.write_text(
                "import tkinter as tk\nr=tk.Tk()\nr.geometry('640x360+5000+5000')\nr.mainloop()\n",
                encoding='utf-8')
            console_script = folder / 'console.py'
            console_script.write_text(
                "import json,pathlib,sys,time\n"
                "marker=pathlib.Path(sys.argv[1]); n=0\n"
                "while True:\n"
                " n+=1\n"
                " data=dict(version=1,phase='ready',state='online' if marker.exists() else 'offline',"
                "sequence=n,activity=n,errors=0)\n"
                " sys.stdout.write('\\x1eRCM_STATUS '+json.dumps(data)+'\\x1f'); sys.stdout.flush()\n"
                " time.sleep(.05)\n", encoding='utf-8')
            marker = folder / 'online'
            marker.touch()
            root = tk.Tk()
            root.geometry('1100x750+5000+5000')
            center = SessionCenter(root, folder, resolve, argv, [])
            debug = []
            center.recovery_spacing = 0
            center.monitor_update = lambda *args: debug.append(args) if args[0] is None else None
            center.pack(fill='both', expand=True)
            def until(predicate, timeout=8):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    root.update()
                    if predicate(): return
                    time.sleep(.01)
                watches = [s['watch'] for s in center.sessions.values() if s.get('watch')]
                self.fail('Tempo esgotado: ' + repr(debug[-5:]) + ' ' + repr([
                    (w.detail, w.auto_recover, w.ever_online, w.offline_at, w.started,
                     w.last_report, w.can_restart_client(time.monotonic())) for w in watches]))
            try:
                root.update()
                console, client = new_profile('console'), new_profile('client')
                client.update(exe=sys.executable, args=f'"{client_script}"')
                spawn = center.spawn_console
                center.spawn_console = lambda *a, **kw: spawn(*a, **kw, _hidden=True)
                self.assertTrue(center.launch_profile(console, (
                    [sys.executable, '-u', str(console_script), str(marker)], str(folder), os.environ.copy())))
                self.assertTrue(center.launch_profile(client))
                c, k = center.sessions[client['id']], center.sessions[console['id']]
                k['group'] = client['id']
                c['console_id'] = console['id']
                w = c['watch'] = ConsoleWatch(time.monotonic(), WatchConfig(after_client=1))
                until(lambda: w.ever_online)
                first, relay = c['proc'].pid, k['proc'].pid
                marker.unlink()
                until(lambda: w.offline_at is not None)
                # Simula o tempo offline já decorrido sem aguardar dois minutos.
                w.started = time.monotonic() - 200
                w.offline_at = time.monotonic() - 121
                until(lambda: time.monotonic() - w.last_report < .04)
                for _ in range(30): root.update(); time.sleep(.01)
                self.assertEqual(c['proc'].pid, first)
                self.assertEqual(k['proc'].pid, relay)
                w.auto_recover = True
                until(lambda: c['proc'].pid != first)
                until(lambda: w.locked)
                self.assertEqual(k['proc'].pid, relay)
                second = c['proc'].pid
                for _ in range(30): root.update(); time.sleep(.01)
                self.assertEqual(c['proc'].pid, second)
            finally:
                processes = [s['proc'] for s in center.sessions.values()]
                for ident in list(center.sessions): center.finish(ident)
                for proc in processes: proc.wait(timeout=5)
                center.closed = True
                root.destroy()
