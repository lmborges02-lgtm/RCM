import os
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest

from monitor import resolve, argv
from session_center import SessionCenter, new_profile


@unittest.skipUnless(os.name == 'nt' and os.environ.get('RO_MONITOR_UI_TESTS') == '1',
                     'Teste visual opcional para Windows')
class EmbeddedWindowTests(unittest.TestCase):
    def test_switch_keeps_parent_and_geometry(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / 'fixture.py'
            fixture.write_text("import tkinter as tk\nr=tk.Tk()\nr.geometry('640x360')\nr.mainloop()",
                               encoding='utf-8')
            root = tk.Tk()
            root.geometry('1100x750+5000+5000')
            center = SessionCenter(root, folder, resolve, argv, [])
            center.pack(fill='both', expand=True)

            def pump(seconds):
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)

            try:
                root.update()
                for i in range(2):
                    profile = new_profile('client')
                    profile.update(name=f'Fixture {i}', exe=sys.executable, args=f'"{fixture}"')
                    center.profiles.append(profile)
                    center.refresh()
                    center.listbox.selection_set(i)
                    center.launch_profile(profile)
                    deadline = time.monotonic() + 8
                    while not center.sessions[profile['id']]['saved'] and time.monotonic() < deadline:
                        pump(.05)
                    self.assertTrue(center.sessions[profile['id']]['saved'])

                sessions = list(center.sessions.values())
                pump(.4)
                parents = [center.host.user.GetParent(s['saved'][0]) for s in sessions]
                geometry = [s['container'].last for s in sessions]
                for i in range(8):
                    center.tabs.select(sessions[i % 2]['page'])
                    pump(.1)
                    for j, session in enumerate(sessions):
                        hwnd = session['saved'][0]
                        self.assertEqual(center.host.user.GetParent(hwnd), parents[j])
                        self.assertFalse(center.host.user.IsIconic(hwnd))
                        self.assertEqual(session['container'].last, geometry[j])
                        self.assertEqual(bool(center.host.user.IsWindowVisible(hwnd)), j == i % 2)
            finally:
                processes = [s['proc'] for s in center.sessions.values()]
                for ident in list(center.sessions):
                    center.finish(ident)
                for proc in processes:
                    proc.wait(timeout=5)
                center.closed = True
                root.destroy()


if __name__ == '__main__':
    unittest.main()
