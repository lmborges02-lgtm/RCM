import os
import unittest
from unittest.mock import patch

from session_io import ConsoleOutputBuffer
from session_metrics import process_sample, gpu_3d_samples
from session_monitor import ConsoleWatch, WatchConfig


class PerformanceTests(unittest.TestCase):
    def test_output_buffer_limits_and_rotates(self):
        buf = ConsoleOutputBuffer(limit=8)
        buf.put(('a', 1, '1234567890'))
        buf.put(('b', 2, 'abcdef'))
        first = buf.drain(budget=6, per_console=3)
        self.assertEqual(first, [('a', 1, '345', 2), ('b', 2, 'abc', 0)])
        self.assertEqual(buf.drain(), [('a', 1, '67890', 0), ('b', 2, 'def', 0)])

    @unittest.skipUnless(os.name == 'nt', 'Requer Windows')
    def test_current_process_metrics(self):
        sample = process_sample(os.getpid())
        self.assertIsNotNone(sample)
        self.assertGreater(sample['private_bytes'], 0)
        self.assertGreater(sample['created'], 0)

    @unittest.skipUnless(os.name == 'nt', 'Requer Windows')
    def test_gpu_counter_parsing(self):
        with patch('session_metrics.subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b'[{"Name":"pid_12_luid_x_engtype_3D","UtilizationPercentage":8},{"Name":"pid_12_other","UtilizationPercentage":4}]'
            self.assertEqual(gpu_3d_samples(), {12: 8})

    def test_recovery_waits_for_window_and_can_disable_idle(self):
        w = ConsoleWatch(0, WatchConfig(startup=30, idle=10, after_client=5, cooldown=2),
                         window_ready=False, recover_idle=False)
        def report(n):
            return dict(sequence=n, activity=0, phase='ready', state='online')
        w.receive(report(1), 0)
        w.receive(report(2), 29)
        self.assertIsNone(w.decide(29))
        self.assertEqual(w.decide(30), ('client', 'janela indisponível'))
        w.action_started('client', 'janela indisponível', 30)
        w.client_started(31)
        w.receive(report(3), 32)
        self.assertIsNone(w.decide(32))
        self.assertEqual(w.decide(36), ('pair', 'janela indisponível'))
        w.window_ready = True
        self.assertIsNone(w.decide(36))
        w.receive(report(4), 50)
        self.assertIsNone(w.decide(50))

    def test_backoff_increases_for_repeated_actions(self):
        w = ConsoleWatch(0, WatchConfig(cooldown=10))
        w.action_started('client', 'desconexão', 0)
        self.assertEqual(w.next_attempt_at, 10)
        w.action_started('pair', 'desconexão', 20)
        self.assertEqual(w.next_attempt_at, 40)

    def test_exited_client_and_console_take_priority(self):
        w = ConsoleWatch(0, client_exited=True)
        w.receive(dict(sequence=1, activity=0, phase='ready', state='online'), 0)
        self.assertEqual(w.decide(1), ('client', 'client encerrado'))
        w.action_started('client', 'client encerrado', 1)
        w.client_started(2)
        w.closed()
        self.assertEqual(w.decide(3), ('pair', 'console encerrado'))
