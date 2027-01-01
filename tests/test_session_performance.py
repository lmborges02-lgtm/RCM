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

    def test_window_and_idle_never_authorize_restart(self):
        w = ConsoleWatch(0, WatchConfig(startup=30, idle=10), window_ready=False, auto_recover=True)
        for t in range(0, 401, 10):
            w.receive(dict(sequence=t+1, activity=0, phase='ready', state='online', errors=t), t)
            self.assertIsNone(w.decide(t))
        self.assertFalse(w.actions)
