import json
import unittest
from session_monitor import ConsoleStream, ConsoleWatch, WatchConfig, PREFIX, END, profile_config


def report(seq, activity=0, state='online', phase='ready'):
    return dict(version=1, sequence=seq, activity=activity, state=state, phase=phase)


class StreamTests(unittest.TestCase):
    def test_split_frames_and_text(self):
        stream = ConsoleStream()
        frame = PREFIX + json.dumps(report(1, 3)) + END
        visible, reports = '', []
        for char in 'antes' + frame + 'depois':
            text, status = stream.feed(char)
            visible += text
            reports.extend(status)
        self.assertEqual(visible + stream.finish(), 'antesdepois')
        self.assertEqual(reports, [report(1, 3)])

    def test_invalid_frame_does_not_become_status(self):
        stream = ConsoleStream()
        _, reports = stream.feed(PREFIX + '{"state":"online"}' + END)
        self.assertEqual(reports, [])

    def test_config_bounds(self):
        config = profile_config(dict(monitor_idle_seconds=1, monitor_offline_seconds='9999'))
        self.assertEqual((config.idle, config.offline), (60, 600))


class WatchTests(unittest.TestCase):
    def make(self):
        return ConsoleWatch(0, WatchConfig(startup=10, offline=5, stale=4, idle=12,
                                           after_client=6, cooldown=2, max_actions=3, action_window=100))

    def test_offline_client_then_pair(self):
        w = self.make()
        w.receive(report(1, state='offline'), 0)
        w.receive(report(2, state='offline'), 9)
        self.assertIsNone(w.decide(9))
        w.receive(report(3, state='offline'), 10)
        self.assertEqual(w.decide(10), ('client', 'desconexão'))
        w.action_started('client', 'desconexão', 10)
        w.client_started(11)
        w.receive(report(4, state='offline'), 15)
        self.assertEqual(w.decide(17), ('pair', 'desconexão'))
        w.action_started('pair', 'desconexão', 17)
        w.reset_console(18)
        w.receive(report(1, 1), 19)
        self.assertIsNone(w.decide(19))
        self.assertEqual(len(w.actions), 2)

    def test_reconnect_cancels_escalation(self):
        w = self.make()
        w.receive(report(1, state='offline'), 0)
        w.receive(report(2, state='offline'), 10)
        w.action_started(*w.decide(10), 10)
        w.client_started(11)
        w.receive(report(3, 1), 12)
        self.assertIsNone(w.decide(12))
        self.assertIsNone(w.incident)

    def test_idle_requires_new_activity_after_client_restart(self):
        w = self.make()
        for t in range(0, 13, 2): w.receive(report(t + 1), t)
        self.assertEqual(w.decide(12), ('client', 'inatividade'))
        w.action_started('client', 'inatividade', 12)
        w.client_started(13)
        w.receive(report(14), 14)
        self.assertIsNone(w.decide(14))
        w.receive(report(16, 1), 16)
        self.assertIsNone(w.decide(16))
        self.assertIsNone(w.incident)

    def test_stale_closed_pause_and_limit(self):
        w = self.make()
        w.receive(report(1), 0)
        self.assertEqual(w.decide(5), ('client', 'console sem resposta'))
        w.closed()
        self.assertEqual(w.decide(5), ('pair', 'console encerrado'))
        w.actions.extend([0, 1, 2])
        self.assertIsNone(w.decide(5))
        self.assertTrue(w.locked)
        w.pause(6)
        self.assertTrue(w.paused)
        w.pause(7)
        self.assertFalse(w.locked)
        self.assertEqual(len(w.actions), 0)

    def test_error_burst_escalates_only_if_errors_continue(self):
        w = self.make()
        first = report(1)
        first['errors'] = 0
        w.receive(first, 0)
        burst = report(2)
        burst['errors'] = 5
        w.receive(burst, 2)
        self.assertEqual(w.decide(2), ('client', 'erros repetidos no console'))
        w.action_started('client', 'erros repetidos no console', 2)
        w.client_started(3)
        again = report(3)
        again['errors'] = 6
        w.receive(again, 4)
        self.assertEqual(w.decide(9), ('pair', 'erros repetidos no console'))
        quiet = report(4)
        quiet['errors'] = 6
        w.receive(quiet, 35)
        self.assertIsNone(w.decide(35))
        self.assertIsNone(w.incident)

    def test_duplicate_status_does_not_keep_alive(self):
        w = self.make()
        w.receive(report(1), 0)
        w.receive(report(1), 4)
        self.assertEqual(w.decide(5), ('client', 'console sem resposta'))


if __name__ == '__main__':
    unittest.main()
