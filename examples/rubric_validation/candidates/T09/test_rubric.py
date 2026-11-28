"""Synthetic scoring tests; no simulator or outside scene data required."""
import json
import math
from types import SimpleNamespace
import unittest

from rubrics import evaluate, DEFAULTS

C = '/World/Container'
L = '/World/Lid'
E = '/World/UnlistedManipulator/Link'
PATHS = DEFAULTS['contactActorPaths'] + [E]
INITIAL_C = DEFAULTS['geometry']['container']['initialPose']
INITIAL_L = DEFAULTS['geometry']['lid']['initialPose']
Z = INITIAL_C[2] + DEFAULTS['geometry']['container']['localMax'][2] - DEFAULTS['geometry']['lid']['localMin'][2]
CLOSED = [*INITIAL_C[:2], Z, 1., 0., 0., 0.]


def contact(a, b, event=2, point=None, impulse=None):
    return (a, b, event, point or [INITIAL_C[0]+.08, INITIAL_C[1], Z-.005274], impulse or [0., 0., .01])


def reports(contacts):
    headers, points, impulses = [], [], []
    for a, b, event, point, impulse in contacts:
        ia, ib = PATHS.index(a), PATHS.index(b)
        headers.append([event, 11, 12, 13, 14, 0, 0, len(points), 1, ia, ib, ia, ib])
        points.append(point)
        impulses.append(impulse)
    return {'contacts_headers': headers, 'contacts_points': points, 'contacts_impulses': impulses}


def snapshot(t, c, l, contacts=(), speed=0.0):
    return {'time': t, 'streams': {'container_pose': c, 'lid_pose': l,
            'container_velocity': [0, 0, 0, speed, 0, 0],
            'lid_velocity': [0, 0, 0, 0, speed, 0], **reports(contacts)}}


class Episode:
    def __init__(self, task=None, initial=INITIAL_L, agent=False):
        self.task = task if task is not None else {}
        self.context = {'contactActorPaths': {'contacts_headers': PATHS},
                        'agentActorPaths': [E] if agent else [], 'hasInstalledAgent': agent}
        self.before = snapshot(0., INITIAL_C, initial)
        self.out = evaluate(self.task, {'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0., 'streams': {}}, 'truth': self.before},
            'runtimeContext': self.context}, None)
        self.time = 0.

    def step(self, l=CLOSED, c=INITIAL_C, contacts=None, speed=0., physical=None, missing=False):
        self.time += .05
        if contacts is None:
            contacts = [contact(C, L, point=[c[0]+.08, c[1], c[2]+.03769])]
        snap = snapshot(self.time, c, l, contacts, speed)
        if missing:
            for k in reports([]):
                del snap['streams'][k]
        facts = {'phase': 'transition', 'truthBefore': self.before, 'truthAfter': snap,
                 'observation': {'time': self.before['time'], 'streams': {}},
                 'nextObservation': {'time': self.time, 'streams': {}},
                 'targetAction': {}, 'executedAction': {}, 'runtimeContext': self.context,
                 'physicalSamples': [] if physical is None else [{'sampleTime': self.time-.01,
                    'streams': reports(physical)}]}
        self.out = evaluate(self.task, facts, self.out['state'])
        self.before = snap
        return self.out['result']['success']

    def settle(self, **kwargs):
        return [self.step(**kwargs) for _ in range(16)]


class RubricTests(unittest.TestCase):
    def test_standard_and_namespace_defaults(self):
        e = Episode(SimpleNamespace(parameters={}))
        self.assertIs(e.out['result']['success'], False)
        e.step(l=[-.1, -.02, .95, 1., 0., 0., 0.], contacts=[contact(L, E, 0)])
        self.assertIs(e.step(contacts=[contact(L, E, 1), contact(C, L)]), False)
        self.assertIn(True, e.settle())
        self.assertTrue(e.out['result']['terminated'])
        self.assertEqual(e.out['result']['reward'], 1.)
        json.dumps(e.out, allow_nan=False)

    def test_exported_parameters(self):
        with open('task_parameters.json') as f:
            self.assertEqual(json.load(f), DEFAULTS)
        self.assertIn(True, Episode({'parameters': DEFAULTS}).settle())

    def test_solver_chatter(self):
        e = Episode()
        successes = []
        for i in range(16):
            l = CLOSED.copy()
            l[0] += .0007 * (-1)**i
            l[3:] = [math.cos(.006), 0., math.sin(.006)*(-1)**i, 0.]
            successes.append(e.step(l=l, speed=.2+.1*(i%4)))
        self.assertIn(True, successes)

    def test_reposition_and_half_turn(self):
        c = [.25, .16, INITIAL_C[2], math.cos(.4), 0., 0., math.sin(.4)]
        l = [.254, .162, Z-.002, -math.sin(.4), 0., 0., math.cos(.4)]
        self.assertIn(True, Episode().settle(c=c, l=l))

    def test_unlisted_external_held(self):
        e = Episode()
        e.step(l=INITIAL_L, contacts=[contact(L, E, 0)])
        self.assertNotIn(True, e.settle(contacts=[contact(C, L), contact(L, E)]))
        self.assertNotIn(True, e.settle())  # empty external reports do not prove release
        e.step(contacts=[contact(L, E, 1), contact(C, L)])
        self.assertIn(True, e.settle())

    def test_container_held(self):
        e = Episode(agent=True)
        self.assertNotIn(True, e.settle(contacts=[contact(C,L), contact(C,E)]))

    def test_substep_regrasp(self):
        e = Episode(agent=True)
        self.assertNotIn(True, e.settle(physical=[contact(L,E,0)],
                         contacts=[contact(C,L),contact(L,E,1)]))

    def test_missing_support(self):
        e = Episode()
        self.assertNotIn(True, e.settle(contacts=[]))
        self.assertIsNone(e.out['result']['success'])

    def test_side_only_contact(self):
        e = Episode()
        self.assertNotIn(True, e.settle(contacts=[contact(C,L, impulse=[.01,0.,0.])]))

    def test_contact_in_open_cavity_is_not_rim_support(self):
        e = Episode()
        self.assertNotIn(True, e.settle(contacts=[contact(C,L, point=[INITIAL_C[0], INITIAL_C[1], Z-.005274])]))

    def test_unresolved_target_contact_does_not_disappear(self):
        e = Episode()
        e.context['contactActorPaths']['contacts_headers'] = PATHS[:-1]
        e.step(contacts=[contact(C,L), contact(L,E)])
        self.assertNotIn(True, e.settle())

    def test_support_lost(self):
        e = Episode()
        e.step()
        e.step(contacts=[contact(C,L,1)])
        self.assertNotIn(True, e.settle(contacts=[]))

    def test_wrong_pose(self):
        for index, delta in [(0,.035),(2,.025),(2,-.035)]:
            with self.subTest(index=index, delta=delta):
                l = CLOSED.copy()
                l[index] += delta
                self.assertNotIn(True, Episode().settle(l=l))
        for q in ([0.,1.,0.,0.],[.70710678,0.,0.,.70710678]):
            self.assertNotIn(True, Episode().settle(l=CLOSED[:3]+q))

    def test_floating_closed_pair(self):
        c, l = INITIAL_C.copy(), CLOSED.copy()
        c[2] += .15
        l[2] += .15
        self.assertNotIn(True, Episode().settle(c=c,l=l))

    def test_preclosed_reset(self):
        self.assertNotIn(True, Episode(initial=CLOSED).settle())

    def test_pose_drift(self):
        e = Episode()
        results = []
        for i in range(20):
            c, l = INITIAL_C.copy(), CLOSED.copy()
            c[0] += .002*i
            l[0] += .002*i
            results.append(e.step(c=c,l=l))
        self.assertNotIn(True, results)

    def test_missing_contacts_interrupt_stability(self):
        e = Episode()
        for _ in range(8):
            self.assertIsNot(e.step(), True)
        self.assertIsNone(e.step(missing=True))
        for _ in range(8):
            self.assertIsNot(e.step(), True)
        self.assertIn(True, e.settle())

    def test_unknown_actor_index(self):
        e = Episode()
        e.context['contactActorPaths']['contacts_headers'] = PATHS[:-1]
        self.assertNotIn(True, e.settle(contacts=[contact(C,L),contact(L,E)]))


if __name__ == '__main__':
    unittest.main(verbosity=2)
