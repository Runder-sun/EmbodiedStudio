"""SYSTEM_VERIFICATION_ONLY GPU routing and sampled worker memory."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runtime import consumption, gpu_reservation


class GpuWorkloadTests(unittest.TestCase):
    def test_only_local_frozen_demonstration_consumption_is_cpu_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            snapshot = root/'runtime'/('a'*64)
            directory = root/'projects/p/revisions/r'
            directory.mkdir(parents=True)
            request = dict(operation='consume',projectId='p',revision='r',requiredOutputs=['demonstrations'])
            with patch.object(consumption.worker,'__file__',str(snapshot/'runtime/worker.py')):
                for reference,expected in [('runtime/'+snapshot.name,True),('runtime/'+('b'*64),False),(None,False)]:
                    (directory/'manifest.json').write_text(json.dumps({'runtimeSnapshotRef':reference}))
                    self.assertEqual(consumption.cpu_only_demonstrations(request,root),expected)
                self.assertFalse(consumption.cpu_only_demonstrations(dict(request,requiredOutputs=['generation','evaluation']),root))

    def test_peak_counts_worker_and_sandbox_descendants_excluding_unrelated_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root/'proc'
            def process(pid, parent, token):
                directory = proc/str(pid)
                directory.mkdir(parents=True)
                values = ['S',str(parent)] + ['0']*17 + [str(token)]
                (directory/'stat').write_text(f'{pid} (worker) '+ ' '.join(values))
            process(101,1,50)
            process(102,101,54)
            process(103,102,57)
            process(104,1,60)
            owns = gpu_reservation._belongs_to_worker
            self.assertFalse(owns(103,101,'wrong',proc))
            device = {'index':2,'uuid':'GPU-fixture'}
            sampler = gpu_reservation.WorkerMemorySamples(root,{'operation':'rollout','device':device},
                'snapshot','driver',16000,{'pid':101,'processToken':'50'})
            with patch.object(gpu_reservation,'_belongs_to_worker',side_effect=lambda *args:owns(*args,proc)), \
                 patch.object(gpu_reservation,'_memory_snapshot',side_effect=[
                     (24564,6000,{101:700,103:400,104:12000},set()),
                     (24564,7000,{101:300,104:13000},{103}),
                 ]):
                self.assertTrue(sampler.sample())
                self.assertFalse(sampler.sample())
            self.assertEqual(sampler.report['observedPeakMiB'],1100)
            self.assertEqual(sampler.report['peakProcessCount'],2)
            self.assertEqual(sampler.report['partialSamples'],1)
            self.assertEqual(sampler.report['samples'],2)

    def test_unavailable_samples_never_become_a_zero_peak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sampler = gpu_reservation.WorkerMemorySamples(root,{'operation':'build','device':{}},
                'snapshot','driver',16000,{'pid':123,'processToken':'50'})
            def unavailable(*args,**kwargs):
                sampler.done.set()
                raise OSError('diagnostic only')
            with patch.object(gpu_reservation, '_memory_snapshot',side_effect=unavailable):
                sampler.run()
            data = json.loads((root/'gpu-memory.json').read_bytes())
            self.assertIsNone(data['observedPeakMiB'])
            self.assertEqual(data['queryErrors'],1)
            self.assertEqual(data['reservedMiB'],16000)

    def test_diagnostic_uses_whole_candidate_list_and_keeps_pinned_entry(self):
        from contextlib import nullcontext
        from setup.replay_controller import diagnostic_device
        first = {'index':0,'uuid':'first'}
        second = {'index':2,'uuid':'second'}
        lease = object()
        with patch.object(gpu_reservation,'reserve_available',return_value=nullcontext((second,lease))) as auto, \
             patch.object(gpu_reservation,'reserve_gpu',return_value=nullcontext(lease)) as pin:
            with diagnostic_device('/fixture',{'device':first,'deviceCandidates':[first,second]},16000) as result:
                self.assertEqual(result,(second,lease))
            auto.assert_called_once_with('/fixture',[first,second],16000)
            pin.assert_not_called()
            with diagnostic_device('/fixture',{'device':first},16000) as result:
                self.assertEqual(result,(first,lease))
            pin.assert_called_once_with('/fixture',first,16000)
