"""System verification only. Real publication and reader checks also run on the compute host."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from importlib.util import find_spec
from runtime import records, worker
from examples.encode_training_row import encode_message_group, training_line


class TraceEfficiencyTests(unittest.TestCase):
    def test_proxy_uses_only_host_marked_observations_and_invalidates_on_error(self):
        replies=[
            {'result':{'streams':{'q':[1]}},'committedObservation':True},
            {'error':'rejected command'},
            {'result':{'streams':{'q':[2]}},'committedObservation':True},
        ]
        proxy=object.__new__(worker.Proxy);proxy.output=io.StringIO();proxy._observation_reply=None
        with patch('sys.stdin',io.StringIO(''.join(json.dumps(r)+'\n' for r in replies))):
            returned=proxy.step({'arm':[1]});returned['streams']['q'][0]=99
            self.assertEqual(proxy.observe()['streams']['q'],[1])
            with self.assertRaises(RuntimeError):proxy.step({})
            self.assertEqual(proxy.observe()['streams']['q'],[2])
        self.assertEqual([json.loads(x)['action'] for x in proxy.output.getvalue().splitlines()],['step','step','observe'])

    def test_cycle_writer_is_byte_identical_for_nested_unicode_null_and_negative_zero(self):
        cycle=dict(observation={'name':'桌','q':[-0.,1.5]},cycleId=0,truthAfter={},label=None)
        cycle['facts']={'phase':'transition','cycleId':0,'truthAfter':{},'observation':cycle['observation']}
        self.assertEqual(records.encode_committed_cycle(cycle),json.dumps(cycle,ensure_ascii=False,allow_nan=False))

    def test_cached_training_fragments_keep_budget_and_raw_line(self):
        msgs=[{'role':'user','content':'第一行\n第二行'}, {'role':'assistant','content':None}]
        frags,size=encode_message_group(msgs)
        enc=lambda x:json.dumps(x,separators=(',',':'),ensure_ascii=False,allow_nan=False)
        self.assertEqual(size,len(enc(msgs)))
        self.assertEqual(training_line(['e'],frags,tag='测试'),enc({'sourceEventIds':['e'],'messages':msgs,'tag':'测试'})+'\n')

    @unittest.skipUnless(find_spec('h5py'), 'requires delivery readers')
    def test_periodic_views_are_bound_to_every_physical_index(self):
        import h5py
        import numpy as np
        from examples.read_delivery import validate_hdf_storage
        from examples.read_frame_window import read_frame_window
        with tempfile.TemporaryDirectory() as tmp,h5py.File(Path(tmp)/'frames.h5','w') as f:
            demo=f.require_group('data/demo_0')
            rgb=np.arange(4*2*2*3,dtype='uint8').reshape(4,2,2,3)
            physical=demo.create_dataset('frame_sources/front',data=rgb)
            ix=np.arange(7)//2
            stored=demo.create_dataset('frame_indices/front',data=ix)
            src=h5py.VirtualSource('.',physical.name,shape=physical.shape)
            for offset,side in enumerate(('obs','next_obs')):
                view=h5py.VirtualLayout((6,2,2,3),dtype='uint8')
                indices=ix[offset:offset+6]
                for phase in range(2):
                    take=indices[phase::2];view[phase::2]=src[int(take[0]):int(take[-1])+1]
                demo.create_virtual_dataset(side+'/front',view)
            self.assertTrue(validate_hdf_storage(f))
            for start,stop in [(0,6),(2,5),(3,3),(5,6)]:
                a,b=read_frame_window(demo,'front',start,stop)
                np.testing.assert_array_equal(a,rgb[ix[start:stop]])
                np.testing.assert_array_equal(b,rgb[ix[start+1:stop+1]])
            stored[2]=0
            with self.assertRaisesRegex(ValueError,'indices'):
                validate_hdf_storage(f)
