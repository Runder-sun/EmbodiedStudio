"""SYSTEM_VERIFICATION_ONLY: task-independent read-only rubric helpers."""
import json
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from runtime.rubric_helpers import (
    contact_connected_components, contact_pairs, external_agent_paths,
    has_external_contact, load_array, quat_angle_rad, resolve_contact_paths,
    update_pose_window,
)


def pose(x=0.0, angle=0.0):
    return [x, 0.0, 0.0, math.cos(angle / 2), 0.0, 0.0, math.sin(angle / 2)]


def header(event, offset, count, actor0=0, actor1=1, collider0=2, collider1=3):
    return [event, 10, 11, 12, 13, 0, 0, offset, count,
            actor0, actor1, collider0, collider1]


class RubricHelpersTests(unittest.TestCase):
    def test_load_inline_and_relative_npy(self):
        np.testing.assert_array_equal(load_array([[1, 2], [3, 4]]), [[1, 2], [3, 4]])
        with tempfile.TemporaryDirectory() as directory:
            previous = Path.cwd()
            try:
                os.chdir(directory)
                Path('arrays').mkdir()
                expected = np.arange(6).reshape(2, 3)
                np.save('arrays/example.npy', expected, allow_pickle=False)
                loaded = load_array({'ref': 'arrays/example.npy'})
                np.testing.assert_array_equal(loaded, expected)
                self.assertFalse(loaded.flags.writeable)
                for invalid in (str(Path.cwd() / 'arrays/example.npy'),
                                '../example.npy', 'arrays/../arrays/example.npy'):
                    with self.subTest(ref=invalid), self.assertRaises(ValueError):
                        load_array({'ref': invalid})
                np.save('object.npy', np.array([{}], dtype=object))
                with self.assertRaises(ValueError):
                    load_array({'ref': 'object.npy'})
            finally:
                os.chdir(previous)

    def test_quaternion_angle(self):
        identity = [1, 0, 0, 0]
        quarter_turn = [math.sqrt(.5), 0, 0, math.sqrt(.5)]
        self.assertEqual(quat_angle_rad(identity, identity), 0.0)
        self.assertEqual(quat_angle_rad([1, 2, 3, 4], [-1, -2, -3, -4]), 0.0)
        self.assertAlmostEqual(quat_angle_rad(identity, quarter_turn), math.pi / 2)
        self.assertAlmostEqual(quat_angle_rad(np.array(identity) * 10, np.array(quarter_turn) * -3), math.pi / 2)
        self.assertAlmostEqual(quat_angle_rad(identity, [0, 1, 0, 0]), math.pi)
        self.assertAlmostEqual(quat_angle_rad([1e300, 0, 0, 0], [0, 1e-300, 0, 0]), math.pi)
        for invalid in ([0, 0, 0, 0], [float('nan'), 0, 0, 1], [1, 0, 0, float('inf')], [1, 0, 0]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                quat_angle_rad(identity, invalid)

    def test_pose_window_stable_despite_velocity_jitter(self):
        window = None
        for i in range(7):
            # High instantaneous angular velocity is immaterial to measured pose drift.
            sample = {'body_pose': pose(.0005 * (i % 2), .005 * (i % 2)),
                      'body_velocity': [0, 0, 0, 0, 0, (-1)**i * 100]}
            window, metrics = update_pose_window(window, np.float64(i / 10),
                {'body': np.array(sample['body_pose']), 'other': pose()}, .6)
            window = json.loads(json.dumps(window, allow_nan=False))
        self.assertAlmostEqual(metrics['durationS'], .6)
        self.assertEqual(metrics['sampleCount'], 7)
        self.assertLess(metrics['maxTranslationM'], .002)
        self.assertLess(metrics['maxRotationRad'], .02)
        self.assertAlmostEqual(metrics['perBody']['body']['translationM'], .0005)
        self.assertAlmostEqual(metrics['perBody']['body']['rotationRad'], .005)
        self.assertEqual(metrics['perBody']['other'], {'translationM': 0.0, 'rotationRad': 0.0})
        json.dumps(metrics, allow_nan=False)

    def test_pose_window_drift_slide_reset_and_no_mutation(self):
        original, _ = update_pose_window([], 0, {'a': pose(), 'b': pose()}, .6)
        window, _ = update_pose_window(original, .2, {'a': pose(.03, .04), 'b': pose()}, .6)
        window, metrics = update_pose_window(window, .6, {'a': pose(), 'b': pose(.01, .1)}, .6)
        self.assertEqual(len(original), 1)
        self.assertAlmostEqual(metrics['maxTranslationM'], .03)
        self.assertAlmostEqual(metrics['maxRotationRad'], .1)
        self.assertEqual(metrics['perBody']['a']['translationM'], .03)
        self.assertEqual(metrics['sampleCount'], 3)
        shifted, metrics = update_pose_window(window, .8, {'a': pose(.03, .04), 'b': pose()}, .6)
        self.assertEqual([row['t'] for row in shifted], [.2, .6, .8])
        self.assertAlmostEqual(metrics['durationS'], .6)
        self.assertAlmostEqual(metrics['perBody']['a']['translationM'], .03)
        shifted[0]['poses']['a'][0] = 5
        self.assertEqual(window[1]['poses']['a'][0], .03)
        latest, metrics = update_pose_window(window, 1.3, {'a': pose(), 'b': pose()}, 0)
        self.assertEqual(len(latest), 1)
        self.assertEqual(metrics['durationS'], 0.0)
        self.assertEqual(update_pose_window(window, 2, {}, .6, active=False), ([], {
            'durationS': 0.0, 'sampleCount': 0, 'maxTranslationM': 0.0,
            'maxRotationRad': 0.0, 'perBody': {}}))

    def test_pose_window_validation(self):
        previous, _ = update_pose_window(None, 1, {'a': pose()}, 1)
        same, metrics = update_pose_window(previous, 1, {'a': pose()}, 1)
        self.assertEqual(metrics['sampleCount'], 2)
        for time_s, poses, duration in ((.9, {'a': pose()}, 1),
                (float('inf'), {'a': pose()}, 1), (2, {'a': pose()}, -1),
                (2, {'a': pose()}, float('nan')), (2, {'a': [0]*7}, 1),
                (2, {'a': pose(float('nan'))}, 1), (2, {'a': [0]*6}, 1)):
            with self.subTest(time=time_s, poses=poses, duration=duration), self.assertRaises(ValueError):
                update_pose_window(previous, time_s, poses, duration)
        self.assertEqual(same[0], previous[0])
        with self.assertRaises(ValueError):
            update_pose_window(previous, 2, {'new_body': pose()}, 1)
        extreme, _ = update_pose_window(None, 0, {'a': pose(-1e308)}, 1)
        with self.assertRaises(ValueError):
            update_pose_window(extreme, 1, {'a': pose(1e308)}, 1)

    def test_pose_window_boundary_tolerance(self):
        previous, _ = update_pose_window(None, 0, {'a': pose()}, .6)
        _, metrics = update_pose_window(previous, .6000000005, {'a': pose()}, .6)
        self.assertEqual(metrics['sampleCount'], 2)
        _, metrics = update_pose_window(previous, .600000002, {'a': pose()}, .6)
        self.assertEqual(metrics['sampleCount'], 1)

    def test_contact_pairs_events_slices_and_impulses(self):
        paths = ['/a', '/b', '/a/collider', '/b/collider']
        streams = {'contacts_headers': [header(0, 0, 2), header(2, 2, 1), header(1, 3, 0)],
                   'points': [[1, 2, 3], [4, 5, 6], [7, 8, 9]],
                   'impulses': [[3, 4, 0], [0, 0, 1], [0, 0, .25]]}
        pairs = contact_pairs({'streams': streams}, paths, points_key='points', impulses_key='impulses')
        self.assertEqual([pair['eventCode'] for pair in pairs], [0, 2])
        self.assertEqual({k: v for k, v in pairs[0].items() if k not in ('points', 'impulses')}, {
            'eventCode': 0, 'actor0': '/a', 'actor1': '/b', 'collider0': '/a/collider',
            'collider1': '/b/collider', 'maxImpulse': 5.0, 'unknownIndex': False})
        np.testing.assert_array_equal(pairs[0]['points'], streams['points'][:2])
        np.testing.assert_array_equal(pairs[1]['impulses'], streams['impulses'][2:3])
        self.assertEqual(pairs[1]['maxImpulse'], .25)
        self.assertEqual(len(contact_pairs(streams, paths, impulses_key='impulses', min_impulse=5)), 1)
        all_pairs = contact_pairs(streams, paths, points_key='points', impulses_key='impulses', include_lost=True)
        self.assertEqual(all_pairs[-1]['eventCode'], 1)
        self.assertEqual(all_pairs[-1]['maxImpulse'], 0.0)
        self.assertEqual(all_pairs[-1]['points'].shape, (0, 3))
        self.assertEqual(len(contact_pairs(streams, paths, min_impulse=10)), 2)
        self.assertEqual(contact_pairs({}, paths), [])
        self.assertEqual(contact_pairs({'contacts_headers': []}, paths), [])

    def test_contact_pairs_unknown_indices_and_invalid_slices(self):
        streams = {'h': [header(0, 0, 1, actor0=-1, collider1=99),
                         header(2, 1, 2), header(2, -1, 1)],
                   'p': [[1, 2, 3]], 'i': [[0, 0, .5], [0, 0, 1], [0, 0, 2]]}
        pairs = contact_pairs(streams, ['a', 'b', 'c', 'd'], headers_key='h', points_key='p', impulses_key='i')
        self.assertTrue(all(pair['unknownIndex'] for pair in pairs))
        self.assertIsNone(pairs[0]['actor0'])
        self.assertIsNone(pairs[0]['collider1'])
        self.assertEqual(pairs[0]['actor1'], 'b')
        self.assertIsNone(pairs[1]['points'])
        self.assertEqual(pairs[1]['maxImpulse'], 2.0)
        self.assertIsNone(pairs[2]['impulses'])
        self.assertEqual(pairs[2]['maxImpulse'], 0.0)
        missing = contact_pairs({'h': [header(0, 0, 1)]}, ['a', 'b', 'c', 'd'], headers_key='h', impulses_key='i')
        self.assertIsNone(missing[0]['impulses'])
        self.assertFalse(missing[0]['unknownIndex'])
        unsigned = np.asarray([header(0, 0, 0, actor0=2**64 - 1)], dtype=np.uint64)
        pair = contact_pairs({'contacts_headers': unsigned}, ['a', 'b', 'c', 'd'])[0]
        self.assertTrue(pair['unknownIndex'])
        self.assertIsNone(pair['actor0'])

    def test_contact_graph_propagation_and_allowed_boundary(self):
        pairs = [('brush', 'debris_0'), ('debris_1', 'debris_0'), ('debris_1', 'debris_2'),
                 ('brush', 'table'), ('table', 'unrelated_debris'), (None, 'brush')]
        allowed = {'debris_0', 'debris_1', 'debris_2', 'unrelated_debris'}
        expected = {'brush', 'debris_0', 'debris_1', 'debris_2'}
        self.assertEqual(contact_connected_components(pairs, ['brush'], allowed), expected)
        self.assertEqual(contact_connected_components(pairs, ['brush']), expected | {'table', 'unrelated_debris'})
        dictionaries = [{'actor0': a, 'actor1': b} for a, b in pairs]
        self.assertEqual(contact_connected_components(dictionaries, ['brush', 'isolated'], allowed), expected | {'isolated'})
        self.assertEqual(contact_connected_components(pairs, []), set())

    def test_runtime_path_resolution_and_legacy_fallback(self):
        facts = {'runtimeContext': {'contactActorPaths': {'z': ['/z'], 'a': ['/a']},
                                    'agentActorPaths': ['/robotSetup', '/other']}}
        params = {'actorPaths': ['/actor'], 'contactPaths': ['/contact'], 'contactActorPaths': ['/legacy']}
        chosen = resolve_contact_paths(facts, params)
        self.assertEqual(chosen, ['/a'])
        chosen.append('/changed')
        self.assertEqual(facts['runtimeContext']['contactActorPaths']['a'], ['/a'])
        self.assertEqual(resolve_contact_paths(facts, params, 'z'), ['/z'])
        self.assertEqual(resolve_contact_paths(facts, params, 'missing'), ['/legacy'])
        self.assertEqual(resolve_contact_paths({}, SimpleNamespace(parameters=params)), ['/legacy'])
        self.assertEqual(resolve_contact_paths({}, {'contactPaths': ['/contact'], 'actorPaths': ['/actor']}), ['/contact'])
        self.assertEqual(resolve_contact_paths({}, {'actorPaths': ['/actor']}), ['/actor'])
        self.assertEqual(resolve_contact_paths({}), [])
        self.assertEqual(external_agent_paths(facts), {'/robotSetup', '/other'})
        self.assertEqual(external_agent_paths({}), set())

    def test_external_contact_exact_and_subtree(self):
        target = {'/World/object'}
        external = {'/World/robotSetup'}
        self.assertTrue(has_external_contact([('/World/object', '/World/robotSetup')], target, external))
        self.assertTrue(has_external_contact([{'actor0': '/World/robotSetup/arm/finger',
            'actor1': '/World/object/collider'}], target, external))
        self.assertFalse(has_external_contact([('/World/object2', '/World/robotSetup/arm'),
            ('/World/object', '/World/robotSetupOther/arm'), ('/World/object', None)], target, external))
        self.assertFalse(has_external_contact([], target, external))

    def test_truth_snapshot_nested_reset_and_transition(self):
        from runtime.rubric_helpers import truth_snapshot
        nested_reset = {
            'phase': 'reset',
            'initialSnapshot': {
                'observation': {'time': 0.0, 'streams': {}},
                'truth': {'time': 0.0, 'streams': {'apple_pose': [0, 0, 0.8, 1, 0, 0, 0]}},
            },
        }
        self.assertEqual(truth_snapshot(nested_reset)['streams']['apple_pose'][2], 0.8)
        flat_reset = {'phase': 'reset', 'initialSnapshot': {'time': 0.0, 'streams': {'x': [1]}}}
        self.assertEqual(truth_snapshot(flat_reset)['streams']['x'], [1])
        transition = {'phase': 'transition', 'truthAfter': {'time': 0.5, 'streams': {'apple_pose': [0.1, 0, 0.8, 1, 0, 0, 0]}}}
        self.assertEqual(truth_snapshot(transition)['time'], 0.5)


if __name__ == '__main__':
    unittest.main()
