"""Synthetic truth-contract tests, not a physical simulator replay."""
import json
import math
import unittest
from types import SimpleNamespace

from rubrics import evaluate


with open('task_parameters.json') as f:
    PARAMS = json.load(f)
PATHS = PARAMS['contactActorPaths']
MUG = PARAMS['geometry']['mug']['initialPose']
RACK = PARAMS['geometry']['rack']['initialPose']
HOOK = PARAMS['geometry']['target_hook']['initialPose'][:3]
EXT = '/World/AddedManipulator/Claw'
EXT2 = '/World/UnregisteredTool/finger'
ALL_PATHS = PATHS + [EXT, EXT2]
RATE = 30


def rotation(angle):
    return [math.cos(angle/2), 0, math.sin(angle/2), 0]


def hanging(point=HOOK, angle=-math.pi/2):
    # Place the outer handle arc (local +X) above the centre of the cup.
    return [point[0]-0.052*math.cos(angle), point[1], point[2]+0.052*math.sin(angle)] + rotation(angle)


def row(actor, collider, point, event=2, impulse=(0, 0, 0.004)):
    return (actor, collider, point, event, impulse)


def hook_row(point=HOOK, name='/World/Rack/Hook1Seg4', **kwargs):
    return row('/World/Rack', name, point, **kwargs)


def snapshot(t, mug=MUG, rack=RACK, contacts=(), velocity=(0,)*6, paths=ALL_PATHS):
    headers, points, impulses = [], [], []
    for actor, collider, point, event, impulse in contacts:
        headers.append([event, 100, 200, 300, 400, 0, 0, len(points), 1,
                        paths.index('/World/Mug'), paths.index(actor),
                        paths.index('/World/Mug/collision/model'), paths.index(collider)])
        points.append(list(point))
        impulses.append(list(impulse))
    return {'time': t, 'streams': {'mug_pose': list(mug), 'rack_pose': list(rack),
            'mug_velocity': list(velocity), 'rack_velocity': [0]*6,
            'contact_headers': headers, 'contact_points': points, 'contact_impulses': impulses}}


class Episode:
    def __init__(self, agent=None, runtime=True, task=None, initial=MUG):
        self.task = task if task is not None else SimpleNamespace(parameters=PARAMS)
        self.context = {'schema': 'sceneagent-rubric-context-v1',
                        'contactActorPaths': {'contact_headers': ALL_PATHS},
                        'agentActorPaths': [agent] if agent else [], 'hasInstalledAgent': bool(agent)} if runtime else None
        self.t = 0
        self.before = snapshot(0, mug=initial)
        self.result = self.run({'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0.0, 'streams': {}}, 'truth': self.before}}, None)

    def run(self, facts, state):
        if self.context is not None:
            facts['runtimeContext'] = self.context
        return evaluate(self.task, facts, state)

    def step(self, mug, contacts=(), rack=RACK, velocity=(0,)*6, omit=(), physical=None):
        self.t += 1/RATE
        after = snapshot(self.t, mug, rack, contacts, velocity)
        for name in omit:
            del after['streams'][name]
        facts = {'phase': 'transition', 'observation': {'time': self.before['time'], 'streams': {}},
                 'nextObservation': {'time': self.t, 'streams': {}}, 'targetAction': {}, 'executedAction': {},
                 'truthBefore': self.before, 'truthAfter': after, 'physicalSamples': physical or []}
        self.result = self.run(facts, self.result['state'])
        json.dumps(self.result, allow_nan=False)
        self.before = after
        return self.result['result']

    def lift(self, contacts=(), rack=RACK):
        pose = list(MUG)
        pose[2] += 0.15
        return self.step(pose, contacts, rack)

    def hang(self, pose=None, contacts=None, **kwargs):
        pose = hanging() if pose is None else pose
        contacts = [hook_row()] if contacts is None else contacts
        for _ in range(24):
            result = self.step(pose, contacts, **kwargs)
        return result


class RubricTests(unittest.TestCase):
    def test_standard(self):
        e = Episode(task={'parameters': {}})
        self.assertFalse(e.result['result']['terminated'])
        e.lift()
        result = e.hang()
        self.assertIs(result['success'], True)
        self.assertTrue(result['terminated'])
        self.assertEqual(result['reward'], 1.0)

    def test_no_runtime_context(self):
        e = Episode(runtime=False, task=SimpleNamespace())
        e.lift()
        self.assertIs(e.hang()['success'], True)

    def test_other_available_hook(self):
        e = Episode()
        e.lift()
        point = [HOOK[0]+0.14, HOOK[1]+0.025, HOOK[2]+0.01]
        self.assertIs(e.hang(hanging(point), [hook_row(point, '/World/Rack/Hook2Blend5')])['success'], True)

    def test_upright_handle_connection(self):
        e = Episode()
        e.lift()
        pose = [HOOK[0]-0.04, HOOK[1], HOOK[2]-0.024, 1, 0, 0, 0]
        self.assertIs(e.hang(pose)['success'], True)

    def test_unresolved_contact_identity(self):
        e = Episode()
        e.lift()
        sample = snapshot(e.t+1/240, hanging(), contacts=[row(EXT2, EXT2, HOOK, event=0)])
        sample['sampleTime'] = sample['time']
        sample['streams']['contact_headers'][0][10] = 99999
        sample['streams']['contact_headers'][0][12] = 99999
        e.step(hanging(), [hook_row()], physical=[sample])
        self.assertIsNone(e.hang()['success'])

    def test_natural_swing_and_chatter(self):
        e = Episode()
        e.lift()
        for i in range(24):
            angle = -math.pi/2+0.12*math.sin(i*0.35)
            result = e.step(hanging(HOOK, angle), [hook_row()], velocity=(0.025, 0, 0, 0, 0.45*(-1)**i, 0))
        self.assertIs(result['success'], True)

    def test_observed_release(self):
        e = Episode(agent=EXT)
        e.lift([row(EXT, EXT, MUG[:3], event=0)])
        e.step(hanging(), [hook_row(), row(EXT, EXT, HOOK)])
        e.step(hanging(), [hook_row(), row(EXT, EXT, HOOK, event=1)])
        self.assertIs(e.hang()['success'], True)

    def test_unknown_tool_release(self):
        e = Episode()
        e.lift([row(EXT2, EXT2, MUG[:3], event=0)])
        self.assertIsNot(e.hang()['success'], True)
        e.step(hanging(), [hook_row(), row(EXT2, EXT2, HOOK, event=1)])
        self.assertIs(e.hang()['success'], True)

    def test_direct_terminal_placement(self):
        e = Episode()
        self.assertIsNot(e.hang()['success'], True)

    def test_already_hanging_at_reset(self):
        e = Episode(initial=hanging())
        e.lift()
        self.assertIsNot(e.hang()['success'], True)

    def test_held_even_if_report_becomes_empty(self):
        e = Episode(agent=EXT)
        e.lift([row(EXT, EXT, MUG[:3], event=0)])
        self.assertIsNot(e.hang()['success'], True)
        self.assertEqual(e.result['result']['details']['released'], False)

    def test_continuous_unregistered_tool_contact(self):
        e = Episode()
        e.lift()
        self.assertIsNot(e.hang(contacts=[hook_row(), row(EXT2, EXT2, HOOK)])['success'], True)

    def test_installed_agent_unverified_release(self):
        e = Episode(agent=EXT)
        e.lift()
        self.assertIsNone(e.hang()['success'])

    def test_rack_shift_then_restore(self):
        e = Episode()
        rack = list(RACK)
        rack[0] += 0.08
        e.lift(rack=rack)
        self.assertIsNot(e.hang()['success'], True)
        self.assertTrue(e.result['result']['details']['rackDisturbed'])

    def test_contact_wrong_rack_part(self):
        e = Episode()
        e.lift()
        self.assertIsNot(e.hang(contacts=[hook_row(name='/World/Rack/Rail')])['success'], True)

    def test_body_not_handle(self):
        e = Episode()
        e.lift()
        body_pose = [HOOK[0], HOOK[1], HOOK[2]-0.038, 1, 0, 0, 0]
        self.assertIsNot(e.hang(body_pose)['success'], True)

    def test_no_support(self):
        e = Episode()
        e.lift()
        self.assertIsNot(e.hang(contacts=[])['success'], True)

    def test_zero_impulse(self):
        e = Episode()
        e.lift()
        self.assertIsNot(e.hang(contacts=[hook_row(impulse=(0, 0, 0))])['success'], True)

    def test_missing_truth(self):
        e = Episode()
        e.lift()
        self.assertIsNone(e.hang(omit=('mug_pose',))['success'])

    def test_missing_contact_points(self):
        e = Episode()
        e.lift()
        self.assertIsNone(e.hang(omit=('contact_points',))['success'])

    def test_large_motion_not_stable(self):
        e = Episode()
        e.lift()
        for i in range(24):
            pose = hanging(HOOK, -math.pi/2 + (0.55 if i%2 else -0.55))
            result = e.step(pose, [hook_row()])
        self.assertIsNot(result['success'], True)

    def test_outer_handle_is_not_threaded(self):
        e = Episode()
        e.lift()
        pose = hanging()
        pose[2] -= 0.008
        self.assertIsNot(e.hang(pose)['success'], True)

    def test_lateral_touch_not_load_bearing(self):
        e = Episode()
        e.lift()
        self.assertIsNot(e.hang(contacts=[hook_row(impulse=(0.004, 0, 0))])['success'], True)

    def test_support_loss_interrupts_stability(self):
        e = Episode()
        e.lift()
        for _ in range(10):
            e.step(hanging(), [hook_row()])
        e.step(hanging(), [hook_row(event=1)])
        for _ in range(8):
            result = e.step(hanging(), [hook_row()])
        self.assertIsNot(result['success'], True)

    def test_physical_samples_reveal_contact_between_boundaries(self):
        e = Episode()
        e.lift()
        sample = snapshot(e.t+1/240, hanging(), contacts=[row(EXT2, EXT2, HOOK, event=0)])
        sample['sampleTime'] = sample['time']
        e.step(hanging(), [hook_row()], physical=[sample])
        self.assertIsNot(e.hang()['success'], True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
