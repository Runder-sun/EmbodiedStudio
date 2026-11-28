"""Check the wall-time accounting on committed rows, including time spent outside the writers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest

from runtime import records
from tests.probe_commit_timing import CommitTiming
from tests.test_records import BASE_IO, COMMAND, RubricFixture, observation


class CommitTimingTests(unittest.TestCase):
    def test_critical_path_partitions_a_cycle_and_restores_instrumentation(self):
        original = records.encode_committed_cycle
        with tempfile.TemporaryDirectory() as name, ExitStack() as stack, ThreadPoolExecutor(2) as pool:
            requests = []
            for i in range(4):
                rec = records.Recorder(Path(name)/str(i), io=BASE_IO)
                stack.callback(rec.close, 'completed')
                before, after = observation(0), observation(.02)
                rec.begin(dict(observation=before, truth=before), RubricFixture())
                requests.append((rec,dict(before=before,after=after,target_action=COMMAND,executed_action=COMMAND,
                                         physical_steps=10,truth_before=before,truth_after=after)))
            profile = CommitTiming()
            published = []
            with ExitStack() as hooks:
                profile.install(hooks)
                seconds = profile.commit(pool, requests, lambda: published.extend(r.cycles for r,_ in requests))
            self.assertEqual(published,[1]*4)
            self.assertIs(records.encode_committed_cycle, original)
            result = profile.result()
            self.assertEqual(result['groups'],1)
            self.assertTrue(all(value>=0 for value in result['criticalWallSeconds'].values()))
            self.assertAlmostEqual(sum(result['criticalWallSeconds'].values()), seconds, places=8)
            self.assertGreater(result['criticalWallSeconds']['durableFlush'],0)
            self.assertGreater(result['criticalWallSeconds']['serialize'],0)
