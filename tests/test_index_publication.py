from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runtime import records
from tests import test_records as fixtures
from tests.probe_index_publication import PHASES, PublicationTrace


class IndexPublication(unittest.TestCase):
    def test_one_failed_replace_keeps_its_old_boundary_and_allows_its_peer_to_commit(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            pool = stack.enter_context(ThreadPoolExecutor(2))
            pairs = [fixtures.GeneratedRecordTransactions().begin(Path(tmp) / str(i)) for i in range(2)]
            for recorder, _ in pairs:
                stack.callback(recorder.close, 'interrupted')
            before, after = fixtures.observation(0), fixtures.observation(.02)
            requests = [(r, dict(before=before, after=after, target_action=fixtures.COMMAND,
                                 executed_action=fixtures.COMMAND, physical_steps=10,
                                 truth_before=before, truth_after=after)) for r, _ in pairs]
            original = Path.replace
            failed = pairs[0][0].directory / 'records.json'

            def rename(temp, dest):
                if dest == failed:
                    raise OSError('injected rename failure')
                return original(temp, dest)

            trace = PublicationTrace()
            with ExitStack() as observed:
                observed.enter_context(patch.object(Path, 'replace', rename))
                trace.install(observed)
                with self.assertRaisesRegex(OSError, 'injected rename failure'):
                    records.commit_group(pool, requests)
            self.assertEqual(len(trace.cycles), 1)
            _, _, lanes = trace.cycles[0]
            self.assertEqual(set(lanes[0]), set(PHASES) - {'directorySync'})
            self.assertEqual(set(lanes[1]), set(PHASES))
            for i, (recorder, grader) in enumerate(pairs):
                index = json.loads((recorder.directory / 'records.json').read_bytes())
                rows, _, tail = records.read_transitions(recorder.directory)
                self.assertEqual((index['committedCycles'], len(rows), grader.state['cycles']), (i,i,i))
                self.assertEqual((tail,recorder.failed), (i==0,i==0))
