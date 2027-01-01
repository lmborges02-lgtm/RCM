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
    def make(self, enabled=False):
        return ConsoleWatch(0, WatchConfig(startup=180, offline=120, stale=20,
                                           idle=12, after_client=30), auto_recover=enabled)

    def offline(self, w, start=10, end=140):
        for t in range(start, end + 1, 10):
            w.receive(report(t + 1, state='offline'), t)

    def test_existing_profiles_only_alert_by_default(self):
        w = self.make()
        w.receive(report(1), 0)
        self.offline(w, end=200)
        self.assertIsNone(w.decide(200))
        self.assertFalse(w.actions)
        self.assertIn('Offline', w.detail)

    def test_errors_silence_missing_window_and_stale_status_never_restart(self):
        w = self.make(True)
        w.window_ready = False
        for t in range(0, 401, 10):
            w.receive(dict(report(t + 1), errors=t), t)
            self.assertIsNone(w.decide(t))
        self.assertIsNone(w.decide(450))
        w.client_exited = True
        self.assertIsNone(w.decide(451))
        w.closed()
        self.assertIsNone(w.decide(452))
        self.assertTrue(w.locked)

    def test_opt_in_requires_prior_online_and_continuous_fresh_offline(self):
        w = self.make(True)
        self.offline(w, end=200)
        self.assertIsNone(w.decide(200))
        w.receive(report(202), 201)
        self.offline(w, start=210, end=320)
        self.assertIsNone(w.decide(320))
        w.receive(report(331, state='unknown'), 330)
        self.offline(w, start=340, end=450)
        self.assertIsNone(w.decide(450))
        w.receive(report(461, state='offline'), 460)
        self.assertEqual(w.decide(460), ('client', 'desconexão confirmada'))
        self.assertIsNone(w.decide(481))
        w.receive(report(501, state='offline'), 500)
        self.assertEqual(w.offline_at, 500)

    def test_only_one_client_restart_and_no_console_escalation(self):
        w = self.make(True)
        w.receive(report(1), 0)
        self.offline(w, end=140)
        # Loading grace must also have elapsed.
        self.assertIsNone(w.decide(140))
        self.offline(w, start=150, end=190)
        action = w.decide(190)
        self.assertEqual(action, ('client', 'desconexão confirmada'))
        w.action_started(*action, 190)
        w.client_started(191)
        self.offline(w, start=200, end=230)
        self.assertIsNone(w.decide(230))
        self.assertTrue(w.locked)
        self.assertEqual(len(w.actions), 1)
        w.rearm(240)
        self.assertFalse(w.locked)
        self.assertFalse(w.actions)
        self.assertFalse(w.ever_online)

    def test_success_does_not_reset_attempt_budget(self):
        w = self.make(True)
        w.receive(report(1), 0)
        self.offline(w, end=190)
        w.action_started(*w.decide(190), 190)
        w.client_started(191)
        w.receive(report(201), 200)
        self.assertIsNone(w.decide(200))
        self.assertIsNone(w.incident)
        self.offline(w, start=210, end=340)
        self.assertIsNone(w.decide(340))
        self.assertTrue(w.locked)

    def test_closed_console_and_duplicate_frames_cannot_authorize_restart(self):
        w = self.make(True)
        w.receive(report(1), 0)
        w.receive(report(2, state='offline'), 10)
        w.receive(report(2, state='offline'), 200)
        self.assertIsNone(w.decide(200))
        w.closed()
        self.assertIsNone(w.decide(201))
        with self.assertRaises(ValueError):
            w.action_started('pair', 'console encerrado', 201)

if __name__ == '__main__':
    unittest.main()
