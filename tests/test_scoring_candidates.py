"""Each generated rubric has its own module names and task-relative fixture files."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = ROOT/'examples/rubric_validation/candidates'


class FrozenCandidateTests(unittest.TestCase):
    def test_sources_match_the_evaluated_candidates(self):
        expected = json.loads((CANDIDATES/'sources.json').read_text())
        actual = {p.parent.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in CANDIDATES.glob('*/rubrics.py')}
        self.assertEqual(actual, expected)

    def test_task_local_synthetic_suites(self):
        for path in sorted(CANDIDATES.glob('*/test_rubric.py')):
            with self.subTest(task=path.parent.name):
                run = subprocess.run([sys.executable, '-B', '-m', 'unittest', '-q', 'test_rubric'],
                                     cwd=path.parent, env={**os.environ, 'PYTHONPATH': str(ROOT)},
                                     capture_output=True, text=True, timeout=90)
                self.assertEqual(run.returncode, 0, run.stderr)
