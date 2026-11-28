"""SYSTEM_VERIFICATION_ONLY: sampling, contact identity and same-pass evidence fixtures."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import numpy as np
from runtime import simulation


class LongRunCostsTests(unittest.TestCase):
    def test_batch_reads_only_due_authorized_paths_in_actual_view_order(self):
        env = object.__new__(simulation.Environment)
        view = Mock()
        view.get_world_poses.side_effect = lambda indices: tuple(SimpleNamespace(numpy=lambda a=a:a) for a in
            (np.array([[i,0,0] for i in indices],dtype=np.float32),np.ones((len(indices),4),np.float32)))
        env._rigid_view = view
        env._body_indices = {'/b':0,'/c':1,'/a':2}
        env.physics_rate=200;env._stream_cache={}
        env.io={'streams':{name:{'rateHz':rate,'visibleToPolicy':vis,'source':{'reader':'rigid_pose','path':'/'+name}}
            for name,rate,vis in [('a',200,True),('b',200,True),('c',50,False)]}}
        result=env._batch_rigid_samples(1,False,False)
        self.assertEqual(set(result),{('rigid_pose','/a'),('rigid_pose','/b')})
        self.assertEqual(result['rigid_pose','/a'][0],2)
        self.assertEqual(result['rigid_pose','/b'][0],0)
        view.get_world_poses.assert_called_once()

    def test_stage_identity_conversion_is_cached_without_changing_raw_header(self):
        env=object.__new__(simulation.Environment)
        env._contact_indices={};env._contact_path_indices={'/World/a':0}
        schema=SimpleNamespace(intToSdfPath=Mock(return_value='/World/a'),sdfPathToInt=Mock(return_value=23))
        self.assertEqual(env._contact_index(23,schema),0)
        self.assertEqual(env._contact_index(23,schema),0)
        schema.intToSdfPath.assert_called_once_with(23)
        schema.sdfPathToInt.assert_called_once_with('/World/a')
        with self.assertRaisesRegex(ValueError,'outside'):env._contact_index(24,schema)

    def test_png_digest_is_reused_only_for_the_same_unchanged_parent_pass(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        from runtime import jobs
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            job = root / 'job'
            job.mkdir()
            image = root / 'frame.png'
            Image.new('RGB', (8, 6)).save(image)
            data = image.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            payload = {'root': str(root), 'operation': 'consume'}
            result = {'passed': True}
            jobs.write_candidate(job, payload, result, [image],
                dict.fromkeys(('records','images','encoder','replicator'), True))
            def required(*_):
                jobs.verify_png(image, digest, (6,8,3))
                return [image]
            def changed(*args):
                files = required(*args)
                replacement = root / 'replacement'
                replacement.write_bytes(data)
                replacement.replace(image)
                return files
            with patch.object(jobs,'file_digest',side_effect=AssertionError('extra hash read')):
                self.assertEqual(jobs.verify_candidate(job,payload,0,required),result)
                with self.assertRaisesRegex(ValueError,'changed'):
                    jobs.verify_candidate(job,payload,0,changed)
            image.write_bytes(b'damaged')
            with self.assertRaisesRegex(ValueError,'digest'):
                jobs.verify_candidate(job,payload,0,required)

    def test_held_frame_hash_reuse_requires_both_original_file_identities(self):
        import hashlib
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            env = object.__new__(simulation.Environment)
            base = Path(tmp).resolve()
            (base/'actual').mkdir()
            env.directory = base/'alias'
            env.directory.symlink_to(base/'actual',target_is_directory=True)
            env.sensor_directory = env.directory/'policy-sensors'
            env._published_frames = {}
            source = env.directory/'frames/front/0.png'
            source.parent.mkdir(parents=True)
            source.write_bytes(b'frame')
            rel = 'frames/front/0.png'
            frame = {'path':rel, 'sha256':hashlib.sha256(b'frame').hexdigest()}
            env.recorder = SimpleNamespace(failed=False, committed_observation={'cameraFrames':{'front':frame}})
            with patch.object(simulation,'_digest',wraps=simulation._digest) as digest:
                env._publish_policy_frames()
                env._publish_policy_frames()
                self.assertEqual(digest.call_count,1)
                source.write_bytes(b'other')
                with self.assertRaisesRegex(ValueError,'changed'):
                    env._publish_policy_frames()
                source.write_bytes(b'frame')
                exposed = env.sensor_directory/rel
                exposed.unlink()
                exposed.write_bytes(b'frame')
                with self.assertRaisesRegex(ValueError,'changed'):
                    env._publish_policy_frames()

    def test_binding_reuse_key_distinguishes_audited_dependencies_and_device(self):
        from runtime.worker import binding_input_digest
        args = [{'files':{'body.usda':'first'}}, {'nodes':{}}, {}, {'camera':{}, 'recordingCameras':{}},
                {'dependencies/resources/mesh.usd':'mesh'}, 0, 'runtime', 'GPU-original', 'driver']
        baseline = binding_input_digest(*args)
        self.assertTrue(baseline)
        for i, changed in [(0,{'files':{'body.usda':'changed'}}), (2,{'clock':480}),
                           (3,{'camera':{'frame':'different'},'recordingCameras':{}}),
                           (4,{}),(5,1),(6,'runtime2'),(7,'GPU-other'),(8,'driver2')]:
            current = list(args)
            current[i] = changed
            self.assertNotEqual(binding_input_digest(*current),baseline)
