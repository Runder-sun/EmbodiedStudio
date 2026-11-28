"""System performance regression fixtures. No synthetic episode qualifies a product."""
import unittest
from unittest.mock import patch
from runtime import records, worker


class CriticalPathTests(unittest.TestCase):
    def test_check_only_does_not_copy_a_discarded_observation(self):
        io = {'ports':{},'streams':{},'clock':{'physicsRateHz':10,'controlRateHz':10}}
        sample = dict(time=0.,simulationTime=1.,timeOrigin=1.,physicsStep=0,stageId=1,streams={},streamStatus={})
        with patch.object(records,'deepcopy',side_effect=AssertionError('unused copy')):
            self.assertIsNone(records.validate_streams(sample,io,check_only=True))
            with self.assertRaises(ValueError):
                records.validate_streams(dict(sample,time=.1),io,check_only=True)

    def test_native_joint_batch_preserves_port_order_and_reads_targets(self):
        from tests.test_native_environment import NativeEnvironmentTests
        fixture = NativeEnvironmentTests()
        env, art = fixture.environment()
        env.io['ports']['arm']['source']['joints'] = ['axis']
        env.io['ports']['slider'] = {'source':{'path':'/World/mechanism','primitive':'joint_position','joints':['slider']}}
        env.io = env._discover_io()
        actual = env._write_ports({'slider':[.03125],'arm':[.25]})
        self.assertEqual(list(actual),['slider','arm'])
        self.assertEqual(actual,{'slider':[.03125],'arm':[.25]})
        self.assertEqual(art.calls,[('position',[[.03125,.25]])])
        self.assertEqual(env.active_targets['slider'],[.03125])

    def test_nested_cache_is_limited_to_registered_unreferenced_completed_interface(self):
        from pathlib import Path
        import tempfile
        from runtime import cache_maintenance as cm
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            job = root/'jobs/j_nested'
            job.mkdir(parents=True)
            (job/'terminal.lock').touch()
            directory = root/'projects/p/consumer-reports/demo'
            location = directory/'interfaces/rev/task'
            location.mkdir(parents=True)
            cache = job/'native-interfaces/rev/task/cache/DerivedDataCache'
            cache.mkdir(parents=True)
            data = cache/'largecachedata_0';data.write_bytes(b'fixture')
            sibling = job/'native-interfaces/other/task/cache/DerivedDataCache'
            sibling.mkdir(parents=True)
            episode = str((location/'episodes/e/manifest.json').relative_to(root))
            worker.save(location/'native-interface-result.json',{'episode':{'artifacts':{'manifest':episode}},
                'termination':{'terminationMode':'official_fast_shutdown'}})
            report = {'artifactRef':str((directory/'report.json').relative_to(root)),'projectId':'p','revision':'rev',
                'evaluation':{'interfaces':[{'taskId':'task','revision':'rev','episodeRef':episode,'nativeInterface':{'passed':True}}]}}
            worker.save(job/'worker-request.json',{'operation':'consume','projectId':'p','jobId':'j_nested','requestId':'demo'})
            worker.save(job/'status.json',{'state':'completed','jobId':'j_nested'})
            worker.save(job/'result.json',report)
            cm.register_interface_caches(job,report)
            with patch.object(cm.sys,'platform','linux'),patch.object(cm,'process_snapshot',return_value=({},set(),[])),patch.object(cm.shutil.rmtree,'avoids_symlink_attacks',True):
                worker.save(job/'candidate.json',{'files':{str(data.relative_to(root)):None}})
                cm.reap(job)
                self.assertTrue(cache.exists())
                worker.save(job/'candidate.json',{'files':{}})
                with patch.object(cm,'process_snapshot',return_value=({}, {str(cache.parent.parent)}, [])):
                    cm.reap(job)
                self.assertTrue(cache.exists())
                cm.reap(job)
            self.assertFalse(cache.exists())
            self.assertTrue(sibling.is_dir())

    def test_recovery_rejects_missing_changed_or_cross_project_checkpoint(self):
        from pathlib import Path
        import hashlib, tempfile
        from runtime import jobs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            d = root/'jobs/j_cpu'; d.mkdir(parents=True)
            text = {'worker.py':b'# fixture','motion-dependencies.json':b'{}'}
            h = hashlib.sha256()
            for k,v in sorted(text.items()):h.update(k.encode()+v)
            snap = root/'runtime'/h.hexdigest()/'runtime';snap.mkdir(parents=True)
            for k,v in text.items():(snap/k).write_bytes(v)
            req = {'root':str(root),'jobId':d.name,'projectId':'p','generationId':'g','operation':'rollout'}
            worker.save(d/'request.json',{'payload':req,'runtimeSnapshot':str(snap)})
            for name,data in [('worker-request.json',req),('worker-process.json',{'pid':13,'processToken':'fixture'}),('candidate.json',{})]:
                worker.save(d/name,data)
            with self.assertRaises(FileNotFoundError):jobs.verification_checkpoint(d,'p','g')
            worker.save(d/'worker-exit.json',dict(exitCode=0,groupExited=True,worker={'pid':13,'processToken':'fixture'},
                requestHash=jobs.payload_digest(req),envelopeSha256=jobs.file_digest(d/'request.json')['sha256'],
                candidateSha256=jobs.file_digest(d/'candidate.json')['sha256']))
            self.assertEqual(jobs.verification_checkpoint(d,'p','g'),(req,snap))
            with self.assertRaises(ValueError):jobs.verification_checkpoint(d,'other','g')
            (d/'candidate.json').write_text('{"changed":true}')
            with self.assertRaises(ValueError):jobs.verification_checkpoint(d,'p','g')
