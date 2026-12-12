"""SYSTEM_VERIFICATION_ONLY. Temporary cache trees, records and frame buffers."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runtime import records
from tests.test_native_records import begin, COMMAND, observation


class PipelineIOTests(unittest.TestCase):
    def test_standalone_worker_uuid_cache_is_reclaimed_but_other_directories_are_not_jobs(self):
        from runtime import cache_maintenance as cm
        with tempfile.TemporaryDirectory() as tmp, patch.object(cm.sys,'platform','linux'), \
                patch.object(cm.shutil.rmtree,'avoids_symlink_attacks',True), \
                patch.object(cm,'process_snapshot',return_value=({},set(),[])):
            root = Path(tmp).resolve()
            for name in ('job_'+'a'*32,'job_not_a_uuid'):
                job = root/'jobs'/name
                cache = job/'kit/cache/DerivedDataCache'
                cache.mkdir(parents=True)
                (cache/'largecachedata_0').write_bytes(b'fixture')
                (job/'terminal.lock').touch()
                (job/'status.json').write_text(json.dumps(dict(jobId=name,state='completed')))
            self.assertEqual([row['jobId'] for row in cm.sweep(root,apply=True)],['job_'+'a'*32])
            self.assertTrue(cache.exists())

    def test_completed_job_keeps_one_result_with_a_digest_in_the_event_log(self):
        import hashlib
        from runtime import jobs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            job = root/'jobs/j_record'
            job.mkdir(parents=True)
            jobs.atomic_json(job/'status.json', {'jobId':job.name,'state':'running'})
            result = {'projectId':'test','observations':[{'text':'sample'*10000}]}
            jobs._terminal(job,'completed',result)
            row = json.loads((job/'events.jsonl').read_bytes())
            self.assertNotIn('result',row)
            self.assertEqual(row['resultSha256'], hashlib.sha256((job/'result.json').read_bytes()).hexdigest())
            receipt = jobs.inspect(root,job.name)
            self.assertEqual(receipt['result'],result)
            self.assertEqual(receipt['events'],[row])
            self.assertEqual(jobs.inspect(root,job.name,cursor=1)['events'],[])
            from examples.read_generation import consume
            project = root/'projects/test'
            project.mkdir(parents=True)
            trace = [dict(eventId='test:1',generationId='g',type='tool_call',actor='codex-mcp',name='job',args={'jobId':job.name}),
                     dict(eventId='test:2',generationId='g',type='tool_result',name='job',callEventId='test:1',result=receipt)]
            (project/'generation-trace.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in trace))
            report = consume(project,'g')
            self.assertTrue(report['passed'],report['issues'])
            (job/'result.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'digest'):
                jobs.inspect(root,job.name)
            (job/'events.jsonl').write_text(json.dumps({'sequence':1,'type':'result','result':result})+'\n')
            jobs.atomic_json(job/'result.json',result)
            self.assertEqual(jobs.inspect(root,job.name)['events'][0]['result'],result)

    def test_cache_sweep_checks_the_same_guards_in_preview_and_apply(self):
        from runtime import cache_maintenance as cm
        with tempfile.TemporaryDirectory() as tmp, patch.object(cm.sys, 'platform', 'linux'), \
                patch.object(cm.shutil.rmtree, 'avoids_symlink_attacks', True), \
                patch.object(cm, 'process_snapshot', return_value=({}, {'j_live'}, [])):
            root = Path(tmp).resolve()
            for key in ('j_old', 'j_live', 'j_active', 'j_shared', 'j_published'):
                job = root/'jobs'/key
                cache = job/'kit/cache/DerivedDataCache'
                cache.mkdir(parents=True)
                (job/'terminal.lock').touch()
                (job/'status.json').write_text(json.dumps(dict(jobId=key, state='running' if key=='j_active' else 'completed')))
                data = cache/'largecachedata_0'
                data.write_bytes(b'x'*8192)
                if key=='j_shared':
                    (job/'outside').hardlink_to(data)
                if key=='j_published':
                    (job/'result.json').write_text(json.dumps({'publicationArtifactDigests':{str(data):'hash'}}))
            old = root/'jobs/j_old/kit/cache/DerivedDataCache'
            report = list(cm.sweep(root))
            self.assertEqual([row['jobId'] for row in report], ['j_old'])
            self.assertTrue(old.is_dir())
            self.assertEqual(report[0]['allocatedBytes'], cm.cache_fingerprint(old,root.stat().st_dev)['allocatedBytes'])
            self.assertEqual(list(cm.sweep(root, apply=True)), report)
            self.assertFalse(old.exists())
            self.assertEqual(len(list((root/'jobs').glob('*/kit/cache/DerivedDataCache/largecachedata_0'))),4)
            self.assertEqual(list(cm.sweep(root, apply=True)), [])

    def test_terminal_cache_retries_a_transient_reader_without_bypassing_live_processes(self):
        from runtime import cache_maintenance as cm
        with tempfile.TemporaryDirectory() as tmp, patch.object(cm.sys, 'platform', 'linux'), \
                patch.object(cm.shutil.rmtree, 'avoids_symlink_attacks', True), patch('time.sleep'):
            job = Path(tmp).resolve()/'jobs/j_transient'
            cache = job/'kit/cache/DerivedDataCache'
            cache.mkdir(parents=True)
            (job/'terminal.lock').touch()
            (job/'status.json').write_text(json.dumps(dict(jobId=job.name,state='completed')))
            blocked = ({}, {job.name}, [])
            clear = ({}, set(), [])
            with patch.object(cm,'process_snapshot', return_value=blocked):
                cm.reap(job)
                self.assertTrue(cache.exists())
            with patch.object(cm,'process_snapshot', side_effect=[blocked,clear,clear]):
                cm.reap(job)
                self.assertFalse(cache.exists())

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
