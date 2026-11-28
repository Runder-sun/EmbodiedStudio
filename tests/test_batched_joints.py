"""Independent policy actions must still reach the correct native articulation row."""
import unittest

import numpy as np

from runtime.batched_joints import JointBatch


class Articulation:
    def __init__(self):
        self.paths = ['/world/b', '/world/d', '/world/a', '/world/c']
        self.dof_names = ['wrist', 'elbow']
        self.targets = np.zeros((4, 2), dtype=np.float32)
        self.writes = 0

    def set_dof_position_targets(self, targets, *, dof_indices, indices=None):
        self.writes += 1
        rows = list(range(4)) if indices is None else indices
        self.targets[np.ix_(rows, dof_indices)] = targets

    def get_dof_position_targets(self, *, dof_indices, indices=None):
        rows = list(range(4)) if indices is None else indices
        return self.targets[np.ix_(rows, dof_indices)]

    def get_dof_positions(self, *, dof_indices):
        return self.targets[:, dof_indices] / 2


class BatchedJointTests(unittest.TestCase):
    def setUp(self):
        self.view = Articulation()
        self.paths = ['/world/'+name for name in 'abcd']
        self.batch = JointBatch(self.view, self.paths, ['elbow', 'wrist'])

    def test_four_feedback_policies_route_actions_and_observations_for_all_1014_cycles(self):
        states = np.zeros((4, 2), dtype=np.float32)
        increments = np.array([[i, -i] for i in range(1, 5)], dtype=np.float32)
        for _ in range(1014):
            targets = states + increments
            executed = self.batch.write('joint_position', targets)
            np.testing.assert_array_equal(executed, targets)
            np.testing.assert_array_equal(self.view.targets, targets[[1, 3, 0, 2], ::-1])
            states = self.batch.read('joint_positions')
            np.testing.assert_array_equal(states, targets/2)
        self.assertEqual(self.view.writes, 1014)

    def test_rejects_missing_duplicate_or_overlapping_bindings_before_any_write(self):
        for roots, joints in [(self.paths[:3], ['elbow']), (self.paths[:-1]+self.paths[:1], ['elbow']),
                              (self.paths, ['elbow', 'elbow']), (self.paths, ['absent'])]:
            with self.subTest(roots=roots,joints=joints), self.assertRaises(ValueError):
                JointBatch(self.view, roots, joints)
        for targets in [np.zeros((1, 2), np.float32), np.full((4, 2), np.nan, np.float32)]:
            with self.assertRaises(ValueError):
                self.batch.write('joint_position', targets)
        self.assertEqual(self.view.writes, 0)

    def test_only_requested_lanes_receive_a_new_target(self):
        values = np.array([[.25, -.5], [.75, .1]], dtype=np.float32)
        np.testing.assert_array_equal(self.batch.write('joint_position', values, lanes=[3, 1]), values)
        np.testing.assert_array_equal(self.batch.read('joint_position_targets')[[3, 1]], values)
        np.testing.assert_array_equal(self.batch.read('joint_position_targets')[[0, 2]], np.zeros((2, 2)))
        with self.assertRaises(ValueError):
            self.batch.write('joint_position', values, lanes=[1, 1])

    def test_rejects_incorrect_native_readback(self):
        self.view.get_dof_position_targets = self.view.get_dof_positions
        with self.assertRaisesRegex(ValueError, 'readback'):
            self.batch.write('joint_position', np.ones((4, 2), np.float32))
