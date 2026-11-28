import unittest
from unittest.mock import Mock

import numpy as np

from runtime.batched_joints import RigidBatch


class BatchedBodiesTests(unittest.TestCase):
    def test_native_body_order_and_origins_for_positions_and_velocities(self):
        view = Mock()
        view.paths=['/b/cup','/a/hand','/a/cup','/b/hand']
        origin=np.array([[0,0,0],[20,0,0]],dtype=np.float32)
        positions=np.array([[24,1,2],[3,3,3],[1,1,2],[26,3,3]],dtype=np.float32)
        rotation=np.tile(np.array([[1,0,0,0]],np.float32),(4,1))
        view.get_world_poses.return_value=positions,rotation
        view.get_velocities.return_value=positions,positions+1
        select={'cup':['/a/cup','/b/cup'],'hand':['/a/hand','/b/hand']}
        bodies=RigidBatch(view,select,origin)
        result=bodies.read(True,True)
        np.testing.assert_equal(result['rigid_pose','cup'][:,:3],[[1,1,2],[4,1,2]])
        np.testing.assert_equal(result['rigid_pose','hand'][:,:3],[[3,3,3],[6,3,3]])
        np.testing.assert_equal(result['rigid_velocity','cup'][:,0],[1,24])
        self.assertEqual(result['rigid_pose','cup'].dtype,np.float32)
        self.assertEqual(view.get_world_poses.call_count,1)
        with self.assertRaises(ValueError):
            RigidBatch(view,{'cup':['/a/cup','/b/cup']},origin)
