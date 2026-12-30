import platform
import subprocess
import sys
import unittest
from pathlib import Path


class ShowVersionTest(unittest.TestCase):
    def test_prints_interpreter_version(self):
        script = Path(__file__).with_name('show_version.py')
        output = subprocess.check_output([sys.executable, str(script)], text=True)
        self.assertEqual(output, platform.python_version() + '\n')
