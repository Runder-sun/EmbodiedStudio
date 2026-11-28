"""Verify the isolated batch recorder's output metadata without claiming native execution."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from tests.probe_parallel_recording import RecordingLane
from runtime.simulation import Environment


class BatchCameraRecordingTests(unittest.TestCase):
    def test_constant_tile_binding_is_saved_once_and_raw_frames_use_frozen_coordinates(self):
        lane = object.__new__(RecordingLane)
        lane.namespace, lane.stage_id = '/World/envs/env_1', 17
        path = lane.namespace+'/camera'
        lane.offset = np.array([20.,0.,0.])
        lane.camera_specs = {'front':dict(primPath=path,video=False,worldFromCamera=np.eye(4).tolist())}
        lane.camera_resources = {}
        with tempfile.TemporaryDirectory() as d:
            lane.directory = Path(d)
            lane.bind_cameras({path:dict(product='/Render/tiled',tileIndex=2)})
            receipt = json.loads((lane.directory/'batch-camera-bindings.json').read_text())
            self.assertEqual(receipt['cameras']['front'],dict(nativePrimPath=path,episodePrimPath='/World/camera',
                                                             renderProduct='/Render/tiled',tileIndex=2))
            shifted = np.eye(4);shifted[:3,3]=lane.offset
            frame = dict(cameraId='front',cameraPrimPath=path,worldFromCamera=shifted.tolist(),renderTileIndex=2)
            with patch.object(Environment,'_save_camera_batch') as save:
                lane._save_camera_batch([(frame,None,'reference')])
            stored = save.call_args.args[0][0][0]
            self.assertEqual(stored['cameraPrimPath'],'/World/camera')
            self.assertEqual(stored['worldFromCamera'],np.eye(4).tolist())
            self.assertNotIn('batchNativePrimPath',stored)
            self.assertNotIn('renderTileIndex',stored)
