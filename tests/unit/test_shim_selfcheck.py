# Sanity check of the test runner itself.
import unittest


class ShimSelfCheck(unittest.TestCase):
    def test_asserts(self):
        self.assertEqual(1 + 1, 2)
        self.assertIn("a", "cat")
        with self.assertRaises(ValueError):
            int("x")
        self.assertAlmostEqual(0.1 + 0.2, 0.3, places=6)
