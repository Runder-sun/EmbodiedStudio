"""Public installer regression tests; these checks never download software."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'setup/install_delivery_readers.py'


class ReaderSetupTests(unittest.TestCase):
    def test_check_reports_missing_receiver_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(SCRIPT), directory, '--check'],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('envs/delivery-readers-v1/bin/python', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
