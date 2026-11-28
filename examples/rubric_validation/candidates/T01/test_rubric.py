"""Synthetic contract tests; not a claim of real physics execution."""
import copy
import json
import math
import unittest
from types import SimpleNamespace

from rubrics import DEFAULT_PARAMETERS, evaluate


P = DEFAULT_PARAMETERS
PATHS = P['contactActorPaths']
OBJECTS = P['objectPaths']
AGENT = '/World/verification_fixture/grasp_pad'
APPLE = 'apple'
BOWL = 'bowl'
BASE = {name: g['initialPose'] for name, g in P['geometry'].items()
        if name not in ('ground', 'table')}
TABLE = OBJECTS['table'] + '/collision'


def pose(x, y, z, angle=0):
    return [x, y, z, math.cos(angle / 2), 0, 0, math.sin(angle / 2)]


def contacts(paths, edges):
    headers, points, impulses = [], [], []
    for a, b, point, impulse in edges:
        i, j = paths.index(a), paths.index(b)
        headers.append([2, 101+i, 101+j, 101+i, 101+j,
                        0, 0, len(points), 1, i, j, i, j])
        points.append(point)
        impulses.append(impulse)
    return dict(contacts_headers=headers, contacts_points=points,
                contacts_impulses=impulses)


def snapshot(t, changes=None, edges=(), paths=PATHS, angular=0):
    streams = {}
    for name, initial in BASE.items():
        streams[name + '_pose'] = list((changes or {}).get(name, initial))
        streams[name + '_velocity'] = [0, 0, 0, 0, 0, angular if name == APPLE else 0]
    streams.update(contacts(paths, edges))
    return {'time': t, 'streams': streams}


class Episode:
    def __init__(self, task=None, explicit_agent=True, include_context=True, initial=None):
        self.task = task if task is not None else {'parameters': P}
        self.paths = PATHS + [AGENT]
        self.context = {
            'schema': 'sceneagent-rubric-context-v1',
            'contactActorPaths': {'contacts_headers': self.paths},
            'agentActorPaths': [AGENT] if explicit_agent else [],
            'hasInstalledAgent': explicit_agent,
            'agentRobots': [],
        } if include_context else None
        self.previous = snapshot(0, initial)
        facts = {'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0.0, 'streams': {}},
            'truth': self.previous}}
        self._evaluate(facts, None)

    def _evaluate(self, facts, state):
        if self.context is not None:
            facts['runtimeContext'] = self.context
        self.output = evaluate(self.task, facts, state)
        # Ensure the worker can serialize and replay the private state.
        self.state = json.loads(json.dumps(self.output['state'], allow_nan=False))
        self.result = self.output['result']
        return self.result['success']

    def step(self, t, changes=None, edges=(), angular=0, sub_edges=None,
             missing=(), sub_changes=None):
        after = snapshot(t, changes, edges, self.paths, angular)
        for stream in missing:
            after['streams'].pop(stream, None)
        facts = {'phase': 'transition',
                 'observation': {'time': self.previous['time'], 'streams': {}},
                 'nextObservation': {'time': t, 'streams': {}},
                 'targetAction': {}, 'executedAction': {},
                 'truthBefore': self.previous, 'truthAfter': after,
                 'physicalSamples': []}
        if sub_edges is not None or sub_changes is not None:
            sample = {'sampleTime': t - 1/120, 'physicsStep': int(t*120)-1,
                      'streams': contacts(self.paths, sub_edges or [])}
            for name, value in (sub_changes or {}).items():
                sample['streams'][name + '_pose'] = value
            facts['physicalSamples'].append(sample)
        success = self._evaluate(facts, self.state)
        self.previous = after
        return success

    def lift(self, contact=True):
        p = pose(-.18, -.08, .94)
        edges = [(OBJECTS[APPLE], AGENT, p[:3], [0, 0, .01])] if contact else []
        return self.step(.05, {APPLE: p}, edges)

    def finish(self, offset=0, z_offset=-.005, angular=0, held=False, support=True,
               jitter=False, extra_edges=(), missing=(), start=.10):
        b = BASE[BOWL]
        for i in range(13):
            x = b[0] + offset + (.001 * math.sin(i) if jitter else 0)
            p = pose(x, b[1], b[2] + z_offset, .012*math.sin(i) if jitter else 0)
            edges = [(OBJECTS[APPLE], OBJECTS[BOWL],
                      [x, b[1], p[2]-.042], [0, 0, .01])] if support else []
            if held:
                edges.append((OBJECTS[APPLE], AGENT, p[:3], [.01, 0, 0]))
            edges += list(extra_edges)
            self.step(start + i*.05, {APPLE: p}, edges, angular, missing=missing)
            if self.result['success'] is True:
                break
        return self.result['success']


class RubricTests(unittest.TestCase):
    def test_standard_release(self):
        e = Episode()
        self.assertIs(e.result['success'], False)
        self.assertIs(e.lift(), False)
        self.assertIs(e.finish(), True)
        self.assertTrue(e.result['terminated'])
        self.assertEqual(e.result['reward'], 1.0)

    def test_jitter_and_rotational_chatter(self):
        for angular in (.2, .35, .5):
            with self.subTest(angular=angular):
                e = Episode(SimpleNamespace(parameters={}))
                e.lift()
                self.assertIs(e.finish(angular=angular, jitter=True), True)

    def test_off_center_higher_landing(self):
        e = Episode()
        e.lift()
        self.assertIs(e.finish(offset=.051, z_offset=.023), True)

    def test_pure_scene_no_robot_context(self):
        e = Episode({'parameters': {}}, include_context=False)
        e.lift(contact=False)
        self.assertIs(e.finish(), True)

    def test_unlabelled_external_actor_release(self):
        e = Episode(explicit_agent=False)
        e.lift()
        self.assertIs(e.finish(), True)

    def test_same_terminal_without_pickup(self):
        e = Episode()
        self.assertIs(e.finish(), False)
        self.assertFalse(e.state['lifted'])

    def test_persistent_grip_explicit(self):
        e = Episode()
        e.lift()
        self.assertIs(e.finish(held=True), False)

    def test_persistent_grip_unlabelled(self):
        e = Episode(explicit_agent=False)
        e.lift()
        self.assertIs(e.finish(held=True), False)

    def test_support_not_observed(self):
        e = Episode()
        e.lift()
        self.assertIsNone(e.finish(support=False))

    def test_no_impulses_no_support_proof(self):
        e = Episode()
        e.lift()
        self.assertIsNone(e.finish(missing=('contacts_impulses',)))

    def test_wrong_support_body(self):
        e = Episode()
        e.lift()
        b = BASE[BOWL]
        self.assertIsNone(e.finish(support=False, extra_edges=[
            (OBJECTS[APPLE], TABLE, [b[0], b[1], b[2]-.047], [0, 0, .01])]))

    def test_disturbance_restored(self):
        for name in ('mug', 'orange1', 'orange2', 'spoon', 'bowl'):
            with self.subTest(name=name):
                e = Episode()
                e.lift()
                displaced = list(BASE[name])
                displaced[0] += .075
                e.step(.075, {name: displaced, APPLE: pose(-.18, -.08, .94)})
                self.assertIs(e.finish(), False)
                self.assertIn(name, e.state['disturbed'])

    def test_intermediate_substep_disturbance(self):
        e = Episode()
        e.lift()
        displaced = list(BASE['mug'])
        displaced[0] += .075
        e.step(.075, {APPLE: pose(-.18, -.08, .94)}, sub_changes={'mug': displaced})
        self.assertIs(e.finish(), False)

    def test_substep_gripper_contact(self):
        e = Episode(explicit_agent=False)
        e.lift()
        b = BASE[BOWL]
        p = pose(b[0], b[1], b[2]-.005)
        for i in range(13):
            e.step(.1+.05*i, {APPLE: p},
                   [(OBJECTS[APPLE], OBJECTS[BOWL], [p[0],p[1],p[2]-.042],[0,0,.01])],
                   sub_edges=[(OBJECTS[APPLE], AGENT, p[:3], [.01, 0, 0])])
        self.assertIs(e.result['success'], False)

    def test_apple_perched_above_rim(self):
        e = Episode()
        e.lift()
        self.assertIs(e.finish(z_offset=.095), False)

    def test_apple_beside_bowl(self):
        e = Episode()
        e.lift()
        self.assertIs(e.finish(offset=.16), False)

    def test_apple_through_bowl_floor(self):
        e = Episode()
        e.lift()
        self.assertIs(e.finish(z_offset=-.05), False)

    def test_incomplete_distractor_history(self):
        e = Episode()
        e.lift()
        e.step(.075, {APPLE: pose(-.18, -.08, .94)}, missing=('mug_pose',))
        self.assertIsNone(e.finish())

    def test_preplaced_reset_never_success(self):
        b = BASE[BOWL]
        e = Episode(initial={APPLE: pose(b[0], b[1], b[2]-.005)})
        e.lift()
        self.assertIs(e.finish(), False)

    def test_reset_already_airborne(self):
        e = Episode(initial={APPLE: pose(-.18, -.08, .94)})
        e.lift()
        self.assertIs(e.finish(), False)

    def test_reset_bowl_already_occupied(self):
        b = BASE[BOWL]
        e = Episode(initial={'orange1': pose(b[0], b[1], b[2]-.01)})
        orange = pose(b[0], b[1], b[2]-.01)
        e.step(.05, {APPLE: pose(-.18, -.08, .94), 'orange1': orange})
        p = pose(b[0], b[1], b[2]-.005)
        for i in range(13):
            e.step(.10+i*.05, {APPLE: p, 'orange1': orange}, [
                (OBJECTS[APPLE], OBJECTS[BOWL], [p[0],p[1],p[2]-.042],[0,0,.01])
            ])
        self.assertIs(e.result['success'], False)

    def test_missing_reset_state(self):
        facts = {'phase': 'transition', 'truthAfter': snapshot(.05)}
        self.assertIsNone(evaluate({}, facts, None)['result']['success'])

    def test_settling_window_not_one_frame(self):
        e = Episode()
        e.lift()
        b = BASE[BOWL]
        p = pose(b[0], b[1], b[2]-.005)
        self.assertIs(e.step(.1, {APPLE:p}, [
            (OBJECTS[APPLE], OBJECTS[BOWL], [p[0],p[1],p[2]-.042], [0,0,.01])
        ]), False)
        self.assertFalse(e.result['terminated'])

    def test_repeated_pose_drift_not_stable(self):
        e = Episode()
        e.lift()
        b = BASE[BOWL]
        for i in range(13):
            p = pose(b[0]+(.018 if i%2 else 0), b[1], b[2]-.005)
            self.assertIsNot(e.step(.1+.05*i, {APPLE:p}, [
                (OBJECTS[APPLE], OBJECTS[BOWL], [p[0],p[1],p[2]-.042], [0,0,.01])
            ]), True)

    def test_input_state_not_mutated(self):
        e = Episode()
        original = copy.deepcopy(e.state)
        facts = {'phase': 'transition', 'truthBefore': e.previous,
                 'truthAfter': snapshot(.05, {APPLE: pose(-.18,-.08,.94)})}
        evaluate(e.task, facts, e.state)
        self.assertEqual(e.state, original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
