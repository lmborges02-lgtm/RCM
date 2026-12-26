import unittest
from session_layout import fitted_size

class FitTests(unittest.TestCase):
    def test_fit_preserves_aspect_and_margins(self):
        w, h, x, y, _ = fitted_size(1600, 900, 16/9)
        self.assertLessEqual(w, 1556)
        self.assertLessEqual(h, 856)
        self.assertAlmostEqual(w / h, 16/9, places=2)
        self.assertAlmostEqual(x, (1600 - w) / 2, delta=1)
        self.assertAlmostEqual(y, (900 - h) / 2, delta=1)

    def test_fraction_is_clamped(self):
        full = fitted_size(1000, 700, 16/9, 1)
        small = fitted_size(1000, 700, 16/9, .5)
        self.assertAlmostEqual(small[0], full[0] / 2, delta=1)
        self.assertEqual(fitted_size(1000, 700, 16/9, 2), full)
        self.assertEqual(fitted_size(1000, 700, 16/9, 0), fitted_size(1000, 700, 16/9, .2))

if __name__ == '__main__':
    unittest.main()
