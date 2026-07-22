"""Unit tests for app.py."""

import unittest

from app import greet


class GreetTests(unittest.TestCase):
    def test_greet_basic(self):
        self.assertEqual(greet("World"), "Hello, World!")


if __name__ == "__main__":
    unittest.main()
