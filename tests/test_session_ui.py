import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import monitor


@unittest.skipUnless(os.name == 'nt' and os.environ.get('RO_MONITOR_UI_TESTS') == '1',
                     'Teste visual opcional para Windows')
class SessionUITests(unittest.TestCase):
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
