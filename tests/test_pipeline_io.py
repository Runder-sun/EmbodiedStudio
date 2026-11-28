"""SYSTEM_VERIFICATION_ONLY. Temporary cache trees, records and frame buffers."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runtime import records
from tests.test_native_records import begin, COMMAND, observation


class PipelineIOTests(unittest.TestCase):
    def test_terminal_maintenance_preserves_published_or_live_cache(self):
        from runtime.cache_maintenance import reap
        with tempfile.TemporaryDirectory() as tmp, patch('runtime.cache_maintenance.sys.platform', 'linux'):
            root = Path(tmp).resolve()
            job = root/'jobs/j_fixture'
            cache = job/'kit/cache/DerivedDataCache'
            cache.mkdir(parents=True)
            (job/'terminal.lock').touch()
            (cache/'sample.dat').write_bytes(b'fixture')
            (job/'status.json').write_text(json.dumps(dict(state='completed', jobId=job.name)))
            receipts = job/'result.json'
            with patch('runtime.cache_maintenance.process_snapshot', return_value=({}, {job.name}, [])):
                reap(job)
            self.assertTrue(cache.exists())
            with patch('runtime.cache_maintenance.process_snapshot', return_value=({}, set(), [])):
                receipts.write_text(json.dumps({'publicationArtifactDigests': {str((cache/'sample.dat').relative_to(root)): 'digest'}}))
                reap(job)
                self.assertTrue(cache.exists())
                receipts.write_text('{}')
                reap(job)
                self.assertFalse(cache.exists())
                self.assertEqual(receipts.read_text(), '{}')

    def test_live_index_round_trips_without_pretty_printing_every_control_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder, _ = begin(tmp)
            try:
                recorder.commit(observation(0), COMMAND, COMMAND, observation(.02), 10,
                    truth_before=observation(0, truth=True), truth_after=observation(.02, truth=True))
                raw = (Path(tmp)/'records.json').read_bytes()
                self.assertEqual(json.loads(raw), recorder.index)
                self.assertNotIn(b'\n  "', raw)
            finally:
                recorder.close('completed')

    def test_committed_prefix_reader_does_not_load_uncommitted_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder, _ = begin(tmp)
            recorder.close('interrupted')
            path = Path(tmp)/'transitions.jsonl'
            with path.open('r+b') as stream:
                stream.seek(32*1024*1024)
                stream.write(b'x')
            with patch.object(Path, 'read_bytes', side_effect=AssertionError('whole trajectory read')):
                rows, _, tail = records.read_transitions(tmp)
            self.assertEqual(rows, [])
            self.assertTrue(tail)
