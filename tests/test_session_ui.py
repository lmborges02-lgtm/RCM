import os
from pathlib import Path
import tempfile
import sys
import time
import traceback
import tkinter as tk
import unittest
from unittest.mock import patch

import monitor
from session_center import new_profile
from session_monitor import ConsoleWatch


@unittest.skipUnless(os.name == 'nt' and os.environ.get('RO_MONITOR_UI_TESTS') == '1',
                     'Teste visual opcional para Windows')
class SessionUITests(unittest.TestCase):
    def test_batch_launch_uses_marked_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.object(monitor, 'BASE', base), patch.object(
                    monitor, 'load_config', return_value={'clients': [], 'restart_interval': 60}):
                root = tk.Tk(); root.geometry('1100x750+5000+5000')
                app = monitor.App(root)
                center = app.session_center
                try:
                    profiles = [new_profile('client') for _ in range(3)]
                    center.profiles = profiles
                    center.refresh()
                    center.marked = {profiles[0]['id'], profiles[2]['id']}
                    center.recovery_spacing = 0
                    opened = []
                    with patch.object(center, 'launch', side_effect=lambda p: opened.append(p['id'])):
                        center.start_batch(True)
                        deadline = time.monotonic() + 3
                        while len(opened) < 2 and time.monotonic() < deadline:
                            root.update(); time.sleep(.01)
                    self.assertEqual(opened, [profiles[0]['id'], profiles[2]['id']])
                finally:
                    app.close()

    def test_running_session_keeps_app_tick_and_displays_console(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            client_file = base / 'client.py'
            client_file.write_text("import tkinter as tk\nr=tk.Tk()\nr.geometry('640x360+5000+5000')\nr.mainloop()\n")
            console_file = base / 'console.py'
            console_file.write_text(
                "import json, time\n"
                "while True:\n"
                " print('console ativo', flush=True)\n"
                " print('\\x1eRCM_STATUS '+json.dumps(dict(version=1,phase='ready',state='online',"
                "sequence=int(time.time()*1000),activity=int(time.time()*1000)))+'\\x1f', end='',flush=True)\n"
                " time.sleep(.1)\n")
            with patch.object(monitor, 'BASE', base), patch.object(
                    monitor, 'load_config', return_value={'clients': [], 'restart_interval': 60}):
                root = tk.Tk()
                root.geometry('1100x750+5000+5000')
                errors = []
                root.report_callback_exception = lambda typ, val, tb: errors.append(''.join(
                    traceback.format_exception(typ, val, tb)))
                app = monitor.App(root)
                center = app.session_center
                client = new_profile('client')
                client.update(exe=sys.executable, args=f'"{client_file}"')
                center.profiles.append(client); center.refresh()
                console = new_profile('console')
                try:
                    root.update()
                    spawn = center.spawn_console
                    center.spawn_console = lambda *a, **kw: spawn(*a, **kw, _hidden=True)
                    center.launch_profile(console, ([sys.executable, '-u', str(console_file)],
                                                    str(base), os.environ.copy()))
                    center.sessions[console['id']]['group'] = client['id']
                    center.launch_profile(client)
                    session = center.sessions[client['id']]
                    session.update(group=client['id'], console_id=console['id'],
                                   watch=ConsoleWatch(time.monotonic()))
                    center.present_sessions()
                    until = time.monotonic() + 3
                    while time.monotonic() < until:
                        root.update(); time.sleep(.01)
                    self.assertFalse(errors, '\n'.join(errors))
                    self.assertNotIn('Falha interna na central', app.log.get('1.0', 'end'))
                    self.assertTrue(session['hwnd'], 'Janela externa não localizada')
                    self.assertIsNotNone(session['watch'].report)
                    self.assertTrue(center.sessions[console['id']].get('child_pid'))
                    self.assertIn('1 ONLINE', app.phase.cget('text'))
                    self.assertEqual(app.monitor_table.get_children(), (client['id'],))
                finally:
                    processes = [s['proc'] for s in center.sessions.values()]
                    for ident in list(center.sessions): center.finish(ident)
                    for proc in processes: proc.wait(timeout=5)
                    center.closed = True
                    app.close()

    def test_dark_app_search_and_focus_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.object(monitor, 'BASE', base), patch.object(
                    monitor, 'load_config', return_value={'clients': [], 'restart_interval': 60}):
                root = tk.Tk()
                root.geometry('1100x750+5000+5000')
                app = monitor.App(root)
                try:
                    root.update()
                    center = app.session_center
                    center.profiles = [
                        dict(id='a', name='Alpha', kind='client', exe='', args='', cwd=''),
                        dict(id='b', name='Beta', kind='client', exe='', args='', cwd='')]
                    center.refresh()
                    center.search.set('beta')
                    self.assertEqual(center.listbox.size(), 1)
                    center.listbox.selection_set(0)
                    self.assertEqual(center.selected()['id'], 'b')
                    with patch.object(root, 'attributes'):
                        center.toggle_focus_mode()
                        root.update()
                        self.assertTrue(center.focus_mode)
                        self.assertFalse(app.header.winfo_ismapped())
                        center.exit_focus_mode()
                        root.update()
                        self.assertTrue(app.header.winfo_ismapped())
                finally:
                    app.close()
