import tests._bootstrap  # noqa: F401
import os
import py_compile
import unittest

from scripts import check_commands, check_imports

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class StaticTests(unittest.TestCase):
    def test_every_python_file_compiles(self):
        count = 0
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for f in filenames:
                if f.endswith(".py"):
                    py_compile.compile(os.path.join(dirpath, f), doraise=True)
                    count += 1
        self.assertGreater(count, 30)

    def test_command_registration_is_consistent(self):
        self.assertEqual(check_commands.check(), [])

    def test_imports_are_sound_with_no_cycles(self):
        self.assertEqual(check_imports.check(), [])


if __name__ == "__main__":
    unittest.main()
