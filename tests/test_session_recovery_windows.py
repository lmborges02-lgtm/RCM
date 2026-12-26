import os
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest

from monitor import resolve, argv
from session_center import SessionCenter, new_profile
from session_monitor import ConsoleWatch, WatchConfig


@unittest.skipUnless(os.name == 'nt' and os.environ.get('RO_MONITOR_UI_TESTS') == '1',
                     'Teste de integração visual opcional para Windows')
class SessionRecoveryTests(unittest.TestCase):
    def test_restart_client_then_pair_in_same_viewport(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            client_script = folder / 'client.py'
            client_script.write_text(
                "import tkinter as tk\nr=tk.Tk()\nr.geometry('640x360')\nr.mainloop()\n",
                encoding='utf-8')
            console_script = folder / 'console.py'
            console_script.write_text(
                "import json, pathlib, sys, time\n"
                "marker=pathlib.Path(sys.argv[1])\n"
                "n=0\n"
                "while True:\n"
                " n+=1\n"
                " data=dict(version=1, phase='ready', state='online' if marker.exists() else 'offline',"
                " sequence=n, activity=n, errors=0)\n"
                " sys.stdout.write('\\x1eRCM_STATUS '+json.dumps(data)+'\\x1f'); sys.stdout.flush()\n"
                " time.sleep(.05)\n",
                encoding='utf-8')
            marker = folder / 'online'
            root = tk.Tk()
            root.geometry('1100x750+5000+5000')
            center = SessionCenter(root, folder, resolve, argv, [])
            center.recovery_spacing = 0
            center.pack(fill='both', expand=True)

            def until(predicate, timeout=10):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    root.update()
                    if predicate(): return
                    time.sleep(.01)
                self.fail('Tempo esgotado aguardando a recuperação')

            try:
                root.update()
                console = new_profile('console')
                client = new_profile('client')
                client.update(exe=sys.executable, args=f'"{client_script}"')
                command = ([sys.executable, '-u', str(console_script), str(marker)],
                           str(folder), os.environ.copy())
                self.assertTrue(center.launch_profile(console, command))
                self.assertTrue(center.launch_profile(client))
                c = center.sessions[client['id']]
                k = center.sessions[console['id']]
                k['group'] = client['id']
                c['console_id'] = console['id']
                center.present_sessions()
                root.update()
                self.assertTrue(center.dock.winfo_ismapped())
                center.toggle_dock()
                root.update()
                self.assertFalse(center.dock_body.winfo_ismapped())
                center.toggle_dock()
                c['watch'] = ConsoleWatch(time.monotonic(), WatchConfig(
                    startup=.4, offline=.2, stale=2, idle=20, after_client=.8,
                    cooldown=0, max_actions=3, action_window=100))
                viewport, page = c['container'], c['page']
                first_client, first_console = c['proc'].pid, k['proc'].pid
                until(lambda: c['proc'].pid != first_client)
                self.assertIs(c['container'], viewport)
                self.assertIs(c['page'], page)
                self.assertEqual(k['proc'].pid, first_console)
                until(lambda: bool(c.get('saved')))
                self.assertEqual(center.host.user.GetParent(c['saved'][0]), viewport.winfo_id())
                second_client = c['proc'].pid
                until(lambda: k['proc'].pid != first_console and c['proc'].pid != second_client)
                marker.touch()
                until(lambda: bool(c.get('saved')) and c['watch'].report is not None
                      and c['watch'].report['state'] == 'online')
                self.assertIs(c['container'], viewport)
                self.assertEqual(center.host.user.GetParent(c['saved'][0]), viewport.winfo_id())
                self.assertIsNone(c['watch'].incident)
            finally:
                processes = [s['proc'] for s in center.sessions.values()]
                for ident in list(center.sessions): center.finish(ident)
                for proc in processes: proc.wait(timeout=5)
                center.closed = True
                root.destroy()
