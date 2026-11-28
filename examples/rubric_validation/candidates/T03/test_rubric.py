"""Synthetic, contract-shaped rubric tests; not a real physics rollout."""
import json
import math
import unittest
from copy import deepcopy
from types import SimpleNamespace

from rubrics import evaluate, DEFAULT_PARAMETERS, ITEMS


GEOMETRY = DEFAULT_PARAMETERS['geometry']
PATHS = DEFAULT_PARAMETERS['objectPaths']
AGENT = '/World/UnspecifiedTool/gripper'
ACTORS = list(PATHS.values()) + [AGENT]


def pose(name, x, y, yaw=0):
    return [x, y, 0.761-GEOMETRY[name]['localMin'][2], math.cos(yaw/2), 0, 0, math.sin(yaw/2)]


def setting():
    return {'plate': pose('plate', 0, -0.12), 'fork': pose('fork', -0.19, -0.12),
            'spoon': pose('spoon', 0.19, -0.12), 'cup': pose('cup', 0.20, 0.08)}


def headers(edges):
    return [[2, 1, 2, 3, 4, 0, 0, i, 1, ACTORS.index(a), ACTORS.index(b), ACTORS.index(a), ACTORS.index(b)]
            for i, (a, b) in enumerate(edges)]


def snapshot(t, poses, edges=None, angular=0.0, extra=None):
    streams = {n+'_pose': list(p) for n, p in poses.items()}
    streams.update({n+'_velocity': [0, 0, 0, 0, 0, angular] for n in poses})
    if edges is not None:
        streams['contacts_headers'] = headers(edges)
    streams.update(extra or {})
    return {'time': t, 'streams': streams}


def context(declare_agent=False):
    return {'schema': 'sceneagent-rubric-context-v1', 'contactActorPaths': {'contacts_headers': ACTORS},
            'agentActorPaths': [AGENT] if declare_agent else [], 'hasInstalledAgent': declare_agent}


def support_edges():
    return [(PATHS[n], PATHS['table']) for n in ITEMS]


class RubricTests(unittest.TestCase):
    def start(self, task=None, initial=None, ctx=None):
        self.task = {} if task is None else task
        self.ctx = context() if ctx is None else ctx
        self.last = snapshot(0, initial or {n: GEOMETRY[n]['initialPose'] for n in ITEMS}, support_edges())
        self.out = evaluate(self.task, {'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0.0, 'streams': {}}, 'truth': self.last}, 'runtimeContext': self.ctx}, None)
        self.assertIs(self.out['result']['success'], False)
        self.assertEqual(set(self.out['state']['initialPoses']), set(ITEMS))

    def step(self, poses, edges, angular=0, extra=None, subs=None):
        now = self.last['time'] + 1/30
        after = snapshot(now, poses, edges, angular, extra)
        facts = {'phase': 'transition', 'observation': {'time': self.last['time'], 'streams': {}},
                 'nextObservation': {'time': now, 'streams': {}}, 'targetAction': {}, 'executedAction': {},
                 'truthBefore': self.last, 'truthAfter': after, 'physicalSamples': subs or [],
                 'runtimeContext': self.ctx}
        self.out = evaluate(self.task, facts, self.out['state'])
        self.last = after
        json.dumps(self.out, allow_nan=False)
        return self.out['result']

    def settle(self, poses, edges, angular=0, extra=None):
        for _ in range(22):
            self.step(poses, edges, angular, extra)
        return self.out['result']

    def test_standard_setting(self):
        self.start()
        result = self.settle(setting(), support_edges())
        self.assertIs(result['success'], True)
        self.assertTrue(result['terminated'])
        self.assertEqual(result['reward'], 1.0)

    def test_namespace_and_solver_chatter(self):
        self.start(SimpleNamespace(parameters={}))
        for i in range(22):
            p = setting()
            p['spoon'][0] += 0.0008 * math.sin(i)
            p['cup'][3:] = [math.cos(0.008*math.sin(i)), 0, 0, math.sin(0.008*math.sin(i))]
            result = self.step(p, support_edges(), angular=0.2 if i%2 else 0.5)
        self.assertIs(result['success'], True)

    def test_rotated_setting_and_seat(self):
        self.start()
        # A different global orientation with the corresponding seat cue.
        p = setting()
        for v in p.values():
            v[0], v[1] = -v[1], v[0]
            v[3:] = [math.sqrt(0.5), 0, 0, math.sqrt(0.5)]
        chair = list(GEOMETRY['chair']['initialPose'])
        chair[0], chair[1] = 0.86, 0
        result = self.settle(p, support_edges(), extra={'chair_pose': chair})
        self.assertIs(result['success'], True)

    def test_loose_diagonal_cup_and_offset_utensils(self):
        self.start()
        p = {'plate': pose('plate', 0.07, -0.10, 0.4), 'fork': pose('fork', -0.15, -0.12, 0.18),
             'spoon': pose('spoon', 0.31, -0.07, -0.20), 'cup': pose('cup', 0.26, 0.15, 0.8)}
        self.assertIs(self.settle(p, support_edges())['success'], True)

    def test_agent_contact_then_release(self):
        self.start(ctx=context(True))
        held = support_edges() + [(PATHS['cup'], AGENT)]
        self.assertIs(self.settle(setting(), held)['success'], False)
        self.assertIs(self.settle(setting(), support_edges())['success'], True)

    def test_unlisted_external_actor_still_held(self):
        self.start()
        result = self.settle(setting(), support_edges()+[(PATHS['plate'], AGENT)])
        self.assertIs(result['success'], False)
        self.assertTrue(result['details']['externalContact'])

    def test_missing_contact_evidence(self):
        self.start()
        self.assertIsNone(self.settle(setting(), None)['success'])

    def test_empty_reports_not_release(self):
        self.start()
        self.assertIsNone(self.settle(setting(), [])['success'])

    def test_explicit_lost_support_clears_cached_evidence(self):
        self.start()
        for _ in range(15):
            self.step(setting(), support_edges())
        edges = [e for e in support_edges() if PATHS['spoon'] not in e]
        lost = headers([(PATHS['spoon'], PATHS['table'])])[0]
        lost[0] = 1
        result = self.step(setting(), edges, extra={'contacts_headers': headers(edges)+[lost]})
        self.assertIsNone(result['success'])
        self.assertFalse(result['details']['supportVerified'])

    def test_unresolved_active_actor_is_unverified(self):
        self.start()
        bad = headers([(PATHS['cup'], AGENT)])[0]
        bad[10] = 9999
        for _ in range(22):
            result = self.step(setting(), support_edges(), extra={'contacts_headers': headers(support_edges())+[bad]})
        self.assertIsNone(result['success'])
        self.assertTrue(result['details']['unknownContact'])

    def test_missing_spoon_support(self):
        self.start()
        edges = [e for e in support_edges() if PATHS['spoon'] not in e]
        self.assertIsNone(self.settle(setting(), edges)['success'])

    def test_floating_cup(self):
        self.start()
        p = setting()
        p['cup'][2] += 0.04
        self.assertIs(self.settle(p, support_edges())['success'], False)

    def test_wrong_handedness(self):
        self.start()
        p = setting()
        p['fork'][0], p['spoon'][0] = p['spoon'][0], p['fork'][0]
        self.assertIs(self.settle(p, support_edges())['success'], False)

    def test_cup_toward_diner(self):
        self.start()
        p = setting()
        p['cup'][1] = -0.30
        self.assertIs(self.settle(p, support_edges())['success'], False)

    def test_table_moved_then_restored(self):
        self.start()
        table = list(GEOMETRY['table']['initialPose'])
        table[0] += 0.15
        self.step(setting(), support_edges(), extra={'table_pose': table})
        result = self.settle(setting(), support_edges(), extra={'table_pose': GEOMETRY['table']['initialPose']})
        self.assertIs(result['success'], False)
        self.assertTrue(result['details']['disturbed'])

    def test_persistent_substep_contact(self):
        self.start()
        for _ in range(22):
            sub = snapshot(self.last['time']+1/120, setting(), support_edges()+[(PATHS['cup'], AGENT)])
            result = self.step(setting(), support_edges(), subs=[sub])
        self.assertIs(result['success'], False)

    def test_drifting_pose(self):
        self.start()
        for i in range(30):
            p = setting()
            p['cup'][0] += 0.002*i
            result = self.step(p, support_edges())
        self.assertIs(result['success'], False)

    def test_already_arranged_at_reset(self):
        self.start(initial=setting())
        self.assertIs(self.settle(setting(), support_edges())['success'], False)

    def test_explicit_parameters(self):
        with open('task_parameters.json') as file:
            parameters = json.load(file)
        self.assertEqual(parameters, DEFAULT_PARAMETERS)
        self.start({'parameters': parameters})
        self.assertIs(self.settle(setting(), support_edges())['success'], True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
