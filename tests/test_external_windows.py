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
class ExternalWindowTests(unittest.TestCase):
    def test_switch_leaves_client_windows_independent(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / 'fixture.py'
            fixture.write_text("import tkinter as tk\nr=tk.Tk()\nr.geometry('640x360+5000+5000')\nr.mainloop()",
                               encoding='utf-8')
            root = tk.Tk()
            root.geometry('1100x750+5000+5000')
            center = SessionCenter(root, folder, resolve, argv, [])
            center.pack(fill='both', expand=True)
            def pump(predicate, timeout=10):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    root.update()
                    if predicate(): return
                    time.sleep(.01)
                self.fail('Tempo esgotado')
            try:
                for i in range(2):
                    profile = new_profile('client')
                    profile.update(name=f'Fixture {i}', exe=sys.executable, args=f'"{fixture}"')
                    center.launch_profile(profile)
                sessions = list(center.sessions.values())
                pump(lambda: all(s.get('hwnd') for s in sessions))
                parents = []
                for s in sessions:
                    hwnd = s['hwnd']
                    center.host.user.GetParent.restype = __import__('ctypes').c_void_p
                    parents.append(center.host.user.GetParent(hwnd))
                for i in range(6):
                    center.tabs.select(sessions[i % 2]['page'])
                    root.update()
                    for j, s in enumerate(sessions):
                        hwnd = s['hwnd']
                        self.assertEqual(center.host.user.GetParent(hwnd), parents[j])
                        self.assertFalse(center.host.user.IsIconic(hwnd))
                        self.assertTrue(center.host.user.IsWindowVisible(hwnd))
            finally:
                processes = [s['proc'] for s in center.sessions.values()]
                for ident in list(center.sessions): center.finish(ident)
                for proc in processes: proc.wait(timeout=5)
                root.destroy()
