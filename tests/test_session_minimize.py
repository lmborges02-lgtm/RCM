import unittest

from session_minimize import StartupMinimizer


class StartupMinimizerTests(unittest.TestCase):
    def test_waits_for_connection_and_stable_window_then_runs_once(self):
        calls = []
        def minimize(hwnd):
            calls.append(hwnd)
            return True
        m = StartupMinimizer(delay=2)
        self.assertEqual(m.update(0, False, 1, 11, 2, 22, minimize), [])
        self.assertEqual(m.update(1, True, 1, 11, 2, 22, minimize), [])
        self.assertEqual(m.update(2, True, 1, 12, 2, 22, minimize), [])
        self.assertEqual(m.update(4, True, 1, 12, 2, 22, minimize),
                         [('client', 'minimized'), ('console', 'minimized')])
        m.update(5, False, 1, 12, 2, 22, minimize)
        self.assertEqual(m.update(8, True, 1, 12, 2, 22, minimize), [])
        self.assertEqual(calls, [12, 22])

    def test_restarted_process_is_minimized_without_reminimizing_other_window(self):
        m = StartupMinimizer(delay=0)
        calls = []
        def minimize(hwnd):
            calls.append(hwnd)
            return True
        m.update(0, True, 1, 11, 2, 22, minimize)
        self.assertEqual(m.update(1, True, 3, 33, 2, 22, minimize), [('client', 'minimized')])
        self.assertEqual(m.update(2, True, 4, 44, 5, 55, minimize),
                         [('client', 'minimized'), ('console', 'minimized')])
        self.assertEqual(calls, [11, 22, 33, 44, 55])

    def test_missing_console_times_out_and_disabled_option_does_nothing(self):
        m = StartupMinimizer(delay=1, timeout=3)
        self.assertEqual(m.update(0, True, 1, 11, 2, None, lambda _: True), [])
        self.assertEqual(m.update(1, True, 1, 11, 2, None, lambda _: True), [('client', 'minimized')])
        self.assertEqual(m.update(3, True, 1, 11, 2, None, lambda _: True), [('console', 'unavailable')])
        self.assertEqual(m.update(4, True, 1, 11, 2, 22, lambda _: True), [])
        self.assertEqual(StartupMinimizer(False, delay=0).update(0, True, 1, 11, 2, 22,
                         lambda _: self.fail('Não deveria minimizar')), [])
