import copy
import json
import math
import unittest
from types import SimpleNamespace

from rubrics import evaluate


PHONE = '/World/objects/o_70686f6e65'
STAND = '/World/Stand'
SEAT = STAND + '/Model/SeatPad'
BACK = STAND + '/Model/Back'
EXTERNAL = '/World/Fixture/Finger'
PATHS = [PHONE, PHONE + '/collision', STAND, SEAT, BACK, EXTERNAL]
CONTEXT = {'schema': 'sceneagent-rubric-context-v1',
           'contactActorPaths': {'contact_headers': PATHS},
           'agentActorPaths': [], 'hasInstalledAgent': False}
INITIAL = {
    'phone_pose': [-.16, -.19, .751442597, -.707106781, .707106781, 0, 0],
    'stand_pose': [.135, -.025, .746942597, 1, 0, 0, 0],
    'user_pose': [-.02, -.365, .754542597, 1, 0, 0, 0],
    'phone_velocity': [0]*6, 'stand_velocity': [0]*6, 'user_velocity': [0]*6,
    'contact_headers': [], 'contact_points': [], 'contact_impulses': [],
}


def seated(offset=0., angle=-30, backward=False):
    s = copy.deepcopy(INITIAL)
    a = math.radians(angle)/2
    q = [math.cos(a), math.sin(a), 0, 0]
    if backward:
        # Rotate 180 degrees about the phone's longitudinal axis.
        q = [0, 0, -q[1], q[0]]
    # Lower edge in the cradle, not a fixed phone centre.
    z = .746942597 + .033 + .06575*math.cos(2*a)
    y = -.025 - .025 - .06575*math.sin(2*a)
    s['phone_pose'] = [.135+offset, y, z, *q]
    add_contact(s, PHONE, STAND, PHONE+'/collision', SEAT,
                [.135+offset, -.05, .746942597+.033])
    return s


def add_contact(s, a, b, ca, cb, point, event=2, impulse=(0, 0, .01)):
    offset = len(s['contact_points'])
    s['contact_headers'].append([event, 10, 11, 12, 13, 0, 0, offset, 1,
                                  PATHS.index(a), PATHS.index(b), PATHS.index(ca), PATHS.index(cb)])
    s['contact_points'].append(point)
    s['contact_impulses'].append(list(impulse))


def snap(t, s):
    return {'time': t, 'streams': copy.deepcopy(s)}


class Episode:
    def __init__(self, task=None, initial=None, context=None):
        self.task = task if task is not None else {'parameters': {}}
        self.context = copy.deepcopy(CONTEXT if context is None else context)
        self.before = snap(0., INITIAL if initial is None else initial)
        self.result = evaluate(self.task, {
            'phase': 'reset', 'initialSnapshot': {
                'observation': {'time': 0., 'streams': {}}, 'truth': self.before},
            'runtimeContext': self.context}, None)

    def step(self, s, physical=()):
        after = snap(self.before['time'] + 1/30, s)
        self.result = evaluate(self.task, {
            'phase': 'transition', 'observation': {'time': self.before['time'], 'streams': {}},
            'nextObservation': {'time': after['time'], 'streams': {}},
            'targetAction': {}, 'executedAction': {},
            'truthBefore': self.before, 'truthAfter': after,
            'physicalSamples': list(physical), 'runtimeContext': self.context},
            self.result['state'])
        self.before = after
        json.dumps(self.result, allow_nan=False)
        return self.result['result']

    def settle(self, s, n=30):
        for _ in range(n):
            r = self.step(s)
        return r


class RubricTests(unittest.TestCase):
    def test_standard(self):
        e = Episode()
        self.assertFalse(e.result['result']['success'])
        self.assertIs(e.settle(seated())['success'], True)
        self.assertTrue(e.result['result']['terminated'])

    def test_namespace_defaults_and_edge(self):
        e = Episode(SimpleNamespace(parameters={}))
        self.assertIs(e.settle(seated(offset=.025, angle=-25))['success'], True)

    def test_chatter_and_small_pose_motion(self):
        e = Episode()
        for i in range(30):
            s = seated(.0006*math.sin(i), -30+.5*math.sin(i))
            s['phone_velocity'] = [0.002, 0, 0, .2+.3*(i%2), 0, 0]
            self.assertIn(e.step(s)['success'], (False, True))
        self.assertIs(e.result['result']['success'], True)

    def test_backward_screen(self):
        self.assertIsNot(Episode().settle(seated(backward=True))['success'], True)

    def test_no_support(self):
        s = seated()
        for key in ('contact_headers', 'contact_points', 'contact_impulses'):
            s[key] = []
        self.assertIsNot(Episode().settle(s)['success'], True)

    def test_external_hold_unlisted_robot(self):
        s = seated()
        add_contact(s, PHONE, EXTERNAL, PHONE+'/collision', EXTERNAL, s['phone_pose'][:3])
        self.assertIs(Episode().settle(s)['success'], False)

    def test_release(self):
        e = Episode()
        s = seated()
        add_contact(s, PHONE, EXTERNAL, PHONE+'/collision', EXTERNAL, s['phone_pose'][:3])
        self.assertIs(e.settle(s)['success'], False)
        self.assertIs(e.settle(seated())['success'], True)

    def test_explicit_lost_event(self):
        e = Episode()
        s = seated()
        add_contact(s, PHONE, EXTERNAL, PHONE+'/collision', EXTERNAL, s['phone_pose'][:3])
        e.step(s)
        s['contact_headers'][-1][0] = 1
        e.step(s)
        self.assertIs(e.settle(seated())['success'], True)

    def test_legacy_path_table_external(self):
        e = Episode(SimpleNamespace(parameters={'contactActorPaths': PATHS}), context={})
        s = seated()
        add_contact(s, PHONE, EXTERNAL, PHONE+'/collision', EXTERNAL, s['phone_pose'][:3])
        self.assertIs(e.settle(s)['success'], False)
        self.assertIs(e.settle(seated())['success'], True)

    def test_external_substep(self):
        e = Episode()
        s = seated()
        held = copy.deepcopy(s)
        add_contact(held, PHONE, EXTERNAL, PHONE+'/collision', EXTERNAL, s['phone_pose'][:3])
        for _ in range(30):
            t = e.before['time'] + 1/120
            r = e.step(s, [snap(t, held)])
        self.assertIs(r['success'], False)

    def test_marker_moved_then_restored(self):
        e = Episode()
        s = copy.deepcopy(INITIAL)
        s['user_pose'][0] += .09
        e.step(s)
        self.assertIs(e.settle(seated())['success'], False)

    def test_terminal_pose_at_reset(self):
        self.assertIsNot(Episode(initial=seated()).settle(seated())['success'], True)

    def test_hover_above_seat(self):
        s = seated()
        s['phone_pose'][2] += .06
        self.assertIsNot(Episode().settle(s)['success'], True)

    def test_lost_only(self):
        s = seated()
        s['contact_headers'][0][0] = 1
        self.assertIsNot(Episode().settle(s)['success'], True)

    def test_missing_contact_stream(self):
        s = seated()
        del s['contact_headers']
        self.assertIsNone(Episode().settle(s)['success'])

    def test_unstable_pose(self):
        e = Episode()
        for i in range(30):
            r = e.step(seated(offset=.012*(-1)**i))
        self.assertIsNot(r['success'], True)

    def test_collision_not_seat(self):
        s = seated()
        s['contact_headers'][0][-1] = PATHS.index(BACK)
        s['contact_points'][0] = s['phone_pose'][:3]
        self.assertIsNot(Episode().settle(s)['success'], True)

    def test_touch_without_bearing_load(self):
        s = seated()
        s['contact_impulses'][0] = [.01, 0, 0]
        self.assertIsNot(Episode().settle(s)['success'], True)

    def test_missing_contact_point_measurement(self):
        s = seated()
        del s['contact_points']
        self.assertIsNone(Episode().settle(s)['success'])

    def test_shifted_stand_on_desk(self):
        e = Episode()
        s = seated()
        for key in ('phone_pose', 'stand_pose'):
            s[key][0] += .10
        s['contact_points'][0][0] += .10
        self.assertIs(e.settle(s)['success'], True)


if __name__ == '__main__':
    unittest.main()
