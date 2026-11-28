"""SYSTEM_VERIFICATION_ONLY. Isolated CPU data, no generated products."""
import importlib.util
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch


class DeepPipelineTests(unittest.TestCase):
    def test_joint_stream_reuses_indices_but_reads_current_buffer(self):
        from tests.test_native_environment import NativeEnvironmentTests
        case = NativeEnvironmentTests()
        env, art = case.environment()
        env.io = env._discover_io()
        src = env.io['streams']['q']['source']
        with patch.object(env, '_native_articulation', side_effect=AssertionError('repeated topology traversal')):
            a = env._read_source(src)
            art.position += 1
            b = env._read_source(src)
        self.assertTrue(((b-a) > .99).all())

    @unittest.skipUnless(importlib.util.find_spec("h5py"), "requires delivery reader environment")
    def test_same_file_frame_views_match_physical_values(self):
        import h5py
        import numpy as np
        from examples.read_delivery import validate_hdf_storage
        with tempfile.TemporaryDirectory() as tmp:
            with h5py.File(Path(tmp)/'data.h5','w') as f:
                pixels = np.arange(4*2*2*3,dtype='uint8').reshape(4,2,2,3)
                source = f.create_dataset('pixels', data=pixels)
                for offset, side in enumerate(('obs','next_obs')):
                    view = h5py.VirtualLayout(shape=(3,2,2,3), dtype='uint8')
                    view[:] = h5py.VirtualSource('.',source.name,shape=source.shape)[offset:offset+3]
                    f.create_virtual_dataset('data/ep/'+side+'/front',view)
                validate_hdf_storage(f)
                np.testing.assert_array_equal(f['data/ep/next_obs/front'][:],pixels[1:])
                hole = h5py.VirtualLayout(shape=(3,2,2,3),dtype='uint8')
                hole[0:2] = h5py.VirtualSource('.',source.name,shape=source.shape)[:2]
                f.create_virtual_dataset('data/incomplete/obs/front',hole)
                with self.assertRaises(ValueError):
                    validate_hdf_storage(f)

    def test_only_requested_array_is_visible_outside_record_root(self):
        import numpy as np
        from runtime import records
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with records.ArrayBlock(root) as block:
                a = records._array_reference(root, np.arange(80), pending_sync=set(), block=block)
                b = records._array_reference(root, np.arange(90), pending_sync=set(), block=block)
            public = root/'sensors'
            records.expose_array(root, public, a)
            np.testing.assert_array_equal(records.read_array(public,a), np.arange(80))
            self.assertFalse((public/b['ref']).exists())
            self.assertFalse(list(public.rglob('*.bin')))
            from examples.read_generation import _array_media
            _array_media(root, a, root)
            qualified = {**a,'ref':str((root/a['ref']).relative_to(root.parent))}
            _array_media(root.parent, qualified, root)
            self.assertEqual(len(list((root/'arrays').glob('*.bin'))), 1)
            with self.assertRaises((ValueError, FileNotFoundError)): records.read_array(public,b)

    def test_automatic_admission_uses_free_second_device(self):
        from contextlib import contextmanager
        from runtime import gpu_reservation as g
        attempted=[]
        @contextmanager
        def attempt(root,device,peak,**options):
            attempted.append((device['index'],peak,options['wait']))
            if device['index']==0:raise g.GpuBusy('reserved')
            yield 'lease'
        devices=[dict(index=i,uuid=str(i)) for i in (0,2)]
        with patch.object(g,'reserve_gpu',attempt),g.reserve_available('/fixture',devices,7000) as (device,lease):
            self.assertEqual((device,lease),(devices[1],'lease'))
        self.assertEqual(attempted,[(0,7000,False),(2,7000,False)])

    def test_small_arrays_are_durable_before_the_record_boundary(self):
        from tests.test_native_records import begin, COMMAND, observation
        from runtime import records
        with tempfile.TemporaryDirectory() as tmp:
            recorder,_ = begin(tmp); recorder.pack_small_arrays=True
            try:
                after=observation(.02,truth=True);after['streams']['nodes']+=1
                with patch.object(records,'_sync_array',side_effect=OSError('block sync')):
                    with self.assertRaisesRegex(OSError,'block sync'):
                        recorder.commit(observation(0),COMMAND,COMMAND,observation(.02),10,
                            truth_before=observation(0,truth=True),truth_after=after)
                self.assertEqual(recorder.cycles,0)
            finally:recorder.close('interrupted')
            self.assertEqual(records.read_transitions(tmp)[0],[])

    def test_warm_prepared_index_avoids_report_walk(self):
        from runtime import assets
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp, sqlite3.connect(':memory:') as db:
            root=Path(tmp)
            assets._index_schema(db)
            assets._sync_prepared(db,root,{})
            with patch.object(Path,'glob',side_effect=AssertionError('warm tree walk')):
                assets._sync_prepared(db,root,{})

    def test_cpu_verifier_rejects_changed_handoff_files(self):
        from runtime import jobs
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            work=root/'work';work.mkdir()
            episode=root/'projects/p/episodes/ep';episode.mkdir(parents=True)
            base=root/'projects/p/revisions/r/manifest.json';base.parent.mkdir(parents=True);base.write_text('{}')
            frame=episode/'frame.png';frame.write_bytes(b'original fixture')
            payload={'operation':'rollout','projectId':'p','root':str(root),'revision':'r'}
            result={'revision':'r','episodes':[{'episode':'ep'}]}
            files=jobs.rollout_output_files(root,payload,result)
            jobs.write_candidate(work,payload,result,files,dict.fromkeys(('records','images','encoder','replicator'),True),rollout_seal=True)
            self.assertEqual(jobs.verify_candidate(work,payload,0,lambda *_:{frame}),result)
            frame.write_bytes(b'modified fixture')
            with self.assertRaisesRegex(ValueError,'digest mismatch'):
                jobs.verify_candidate(work,payload,0,lambda *_:{frame})

    def test_v2_installation_relocates_without_stored_base_copy(self):
        import json,shutil
        from runtime import worker
        from tests.test_robot_setup import RobotSetupContractsTests
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            base,manifest,world,delta,descriptor,ref=RobotSetupContractsTests().installed_fixture(root)
            descriptor['schema']='sceneagent-robot-setup-v2'
            for k in ('sourceDigests','frozenArtifactDigests','assets'):
                descriptor['environment']['assets'].update({'base/'+n:h for n,h in manifest[k].items()})
            (delta/'manifest.json').write_text(json.dumps(descriptor))
            shutil.rmtree(delta/'base')
            published=root/'jobs/creator/result.json'
            row=json.loads(published.read_bytes());row['robotSetupSha256']=worker.digest(delta/'manifest.json')
            row['publicationArtifactDigests'][ref]=row['robotSetupSha256'];published.write_text(json.dumps(row))
            new=root/'detached'
            for name in ('projects','jobs'):shutil.copytree(root/name,new/name)
            with patch.object(worker,'runtime_key',return_value='current'),patch.object(worker,'verify_inputs',return_value=set()):
                view,_,owner,required=worker.robot_environment(new,new/'projects/p',new/'projects/p/revisions/base',
                        manifest,world,{'robotSetupRef':ref})
                self.assertEqual((view/'base/rubrics.py').read_bytes(),(base/'rubrics.py').read_bytes())
                self.assertFalse((new/ref).with_name('base').exists())
                self.assertTrue(all(p.is_relative_to(new) for p in required))
                owner._installation_directory.cleanup()

    def test_startup_wait_reports_evidence_without_summing_overlapping_messages(self):
        import json
        from runtime import jobs
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'isaac-sdk.log').write_text(
                "[Info] driver shader cache path = '/cache/rtx'\n"
                '[Info] Waiting for compilation of ray tracing shaders: 30 seconds so far\n'
                '[Info] Waiting for compilation of ray tracing shaders: 60 seconds so far\n'
                '[62,123ms] Simulation App Startup Complete\n')
            jobs.sdk_startup_report(root)
            j=json.loads((root/'sdk-startup.json').read_bytes())
            self.assertEqual(j['reportedCachePaths'],['/cache/rtx'])
            self.assertEqual(j['loggedShaderWaitLowerBoundsSeconds'],{'driver':60})
            self.assertEqual(j['startupCompleteLogSeconds'],62.123)
            self.assertIsNone(j['captureRenderCalls'])
