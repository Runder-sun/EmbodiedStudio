"""基于冻结事实结构的评分逻辑单测，不使用模拟器或外部数据。"""
import json
import math
from types import SimpleNamespace
import unittest

from rubrics import DEFAULTS, evaluate

CUBE_START = [-0.34, -0.055, 0.787, 1, 0, 0, 0]
CYLINDER_START = [-0.2, 0.065, 0.787, 1, 0, 0, 0]
LIFTED = [-0.34, -0.055, 0.90, 1, 0, 0, 0]
OVER_BIN = [0.28, 0, 0.90, 1, 0, 0, 0]
SEATED = [0.28, 0, 0.786, 1, 0, 0, 0]
AGENT = '/World/verification_fixture/finger'
ACTORS = DEFAULTS['contactActorPaths'] + [AGENT, AGENT + '/collider']
CUBE = '/World/green_cube'
FLOOR = '/World/target_bin/shape_0'
WALL = '/World/target_bin/shape_1'
MAT = '/World/mat/shape_0'


def snapshot(time, cube, cylinder=CYLINDER_START, contacts=(), velocity=None):
    headers, points, impulses = [], [], []
    for actor, event, point in contacts:
        offset = len(points)
        count = int(point is not None)
        if count:
            points.append(point)
            impulses.append([0, 0, 0.008])
        index = ACTORS.index(actor)
        collider = ACTORS.index(AGENT + '/collider') if actor == AGENT else index
        headers.append([event, 100, 200 + index, 300, 400 + index, 0, 0,
                        offset, count, ACTORS.index(CUBE), index,
                        ACTORS.index(CUBE + '/shape_0'), collider])
    return {'time': time, 'streams': {
        'green_cube_pose': list(cube), 'distractor_cyl_pose': list(cylinder),
        'green_cube_velocity': [0] * 6 if velocity is None else list(velocity),
        'distractor_cyl_velocity': [0] * 6,
        'contacts_headers': headers, 'contacts_points': points, 'contacts_impulses': impulses,
    }}


def support(cube=SEATED):
    return (FLOOR, 2, [cube[0], cube[1], 0.756])


class Episode:
    def __init__(self, task=None, explicit_agent=True):
        self.task = SimpleNamespace(parameters={}) if task is None else task
        self.context = {'schema': 'sceneagent-rubric-context-v1',
                        'contactActorPaths': {'contacts_headers': ACTORS},
                        'agentActorPaths': [AGENT] if explicit_agent else [],
                        'agentRobots': [], 'hasInstalledAgent': explicit_agent}
        self.previous = snapshot(0.0, CUBE_START, contacts=[(MAT, 2, [-0.34, -0.055, 0.756])])
        facts = {'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0.0, 'streams': {}}, 'truth': self.previous},
            'runtimeContext': self.context}
        result = evaluate(self.task, facts, None)
        self.state, self.result = result['state'], result['result']

    def step(self, cube, contacts=(), cylinder=CYLINDER_START, velocity=None, samples=(), drop=()):
        time = round(self.previous['time'] + 0.05, 8)
        current = snapshot(time, cube, cylinder, contacts, velocity)
        for key in drop:
            del current['streams'][key]
        facts = {'phase': 'transition',
                 'observation': {'time': self.previous['time'], 'streams': {}},
                 'nextObservation': {'time': time, 'streams': {}},
                 'targetAction': {}, 'executedAction': {},
                 'truthBefore': self.previous, 'truthAfter': current,
                 'physicalSamples': list(samples), 'runtimeContext': self.context}
        result = evaluate(self.task, facts, self.state)
        # 状态必须能够无损跨评分进程交换。
        self.state = json.loads(json.dumps(result['state'], allow_nan=False))
        self.result = json.loads(json.dumps(result['result'], allow_nan=False))
        self.previous = current
        return self.result

    def pick_up(self):
        self.step(CUBE_START, [(AGENT, 0, [-0.34, -0.055, 0.787])])
        self.step(LIFTED, [(AGENT, 2, [-0.34, -0.055, 0.90])])
        self.step(OVER_BIN, [(AGENT, 2, [0.28, 0, 0.90])])

    def settle(self, cube=SEATED, contacts=None, velocity=None, frames=12):
        for _ in range(frames):
            self.step(cube, [support(cube)] if contacts is None else contacts, velocity=velocity)
        return self.result


class RubricTests(unittest.TestCase):
    def test_reset_nested_and_standard_release(self):
        ep = Episode()
        self.assertFalse(ep.result['success'])
        ep.pick_up()
        ep.step(SEATED, [(AGENT, 1, None), support()])
        self.assertTrue(ep.settle()['success'])
        self.assertTrue(ep.result['terminated'])
        self.assertEqual(ep.result['reward'], 1.0)

    def test_agent_inferred_from_runtime_paths_and_dict_task(self):
        ep = Episode({'parameters': {}}, explicit_agent=False)
        ep.pick_up()
        self.assertTrue(ep.settle()['success'])

    def test_parameter_fallback_without_parameters(self):
        ep = Episode(SimpleNamespace())
        ep.pick_up()
        self.assertTrue(ep.settle()['success'])

    def test_solver_chatter_and_micro_motion(self):
        ep = Episode()
        ep.pick_up()
        for i in range(12):
            angle = 0.007 * (-1)**i
            cube = [0.28 + 0.0005 * (-1)**i, 0, 0.786,
                    math.cos(angle / 2), 0, 0, math.sin(angle / 2)]
            cyl = [-0.2 + 0.0008 * (-1)**i, 0.065, 0.7865, 1, 0, 0, 0]
            ep.step(cube, [support(cube)], cylinder=cyl,
                    velocity=[0.01, 0, 0, 0, 0, (-1)**i * (0.2 + 0.3 * (i % 2))])
        self.assertTrue(ep.result['success'])

    def test_near_inner_corner_and_yaw(self):
        ep = Episode()
        ep.pick_up()
        # 45 度偏航后的投影半宽约 42.4 毫米；靠近两个内壁仍合法。
        cube = [0.28 + 0.079, 0.074, 0.786, math.cos(math.pi/8), 0, 0, math.sin(math.pi/8)]
        self.assertTrue(ep.settle(cube)['success'])

    def test_same_terminal_position_without_pickup(self):
        ep = Episode()
        self.assertFalse(ep.settle()['success'])

    def test_airborne_without_agent_contact(self):
        ep = Episode()
        ep.step(LIFTED)
        ep.step(OVER_BIN)
        self.assertFalse(ep.settle()['success'])

    def test_touched_but_never_lifted(self):
        ep = Episode()
        ep.step(CUBE_START, [(AGENT, 0, CUBE_START[:3])])
        self.assertFalse(ep.settle()['success'])

    def test_elevated_but_supported_by_scene_is_not_pickup(self):
        ep = Episode()
        ep.step(CUBE_START, [(AGENT, 0, CUBE_START[:3])])
        ep.step([0.41, 0, 0.815, 1, 0, 0, 0],
                [(AGENT, 2, [0.41, 0, 0.815]), (WALL, 2, [0.41, 0, 0.785])])
        self.assertFalse(ep.settle()['success'])

    def test_touch_then_unassisted_airborne_is_not_pickup(self):
        ep = Episode()
        ep.step(CUBE_START, [(AGENT, 0, CUBE_START[:3])])
        ep.step(LIFTED)
        ep.step(OVER_BIN)
        self.assertFalse(ep.settle()['success'])

    def test_persistent_gripper_and_floor_contact(self):
        ep = Episode()
        ep.pick_up()
        result = ep.settle(contacts=[support(), (AGENT, 2, [0.28, 0, 0.80])])
        self.assertFalse(result['success'])
        self.assertTrue(result['details']['externalContact'])

    def test_empty_reports_do_not_prove_release(self):
        ep = Episode()
        ep.pick_up()
        self.assertFalse(ep.settle(contacts=[])['success'])

    def test_wall_contact_or_airborne_not_supported(self):
        ep = Episode()
        ep.pick_up()
        self.assertFalse(ep.settle(contacts=[(WALL, 2, [0.40, 0, 0.78])])['success'])
        self.assertFalse(ep.settle(cube=[0.28, 0, 0.83, 1, 0, 0, 0])['success'])

    def test_overlapping_wall_and_outside_bin(self):
        ep = Episode()
        ep.pick_up()
        self.assertFalse(ep.settle(cube=[0.39, 0, 0.786, 1, 0, 0, 0])['success'])

    def test_distractor_displaced_then_restored(self):
        ep = Episode()
        ep.pick_up()
        shifted = [-0.18, 0.065, 0.787, 1, 0, 0, 0]
        ep.step(OVER_BIN, cylinder=shifted)
        self.assertFalse(ep.settle()['success'])
        self.assertTrue(ep.result['details']['distractorViolation'])

    def test_distractor_displaced_and_restored_within_one_control_step(self):
        ep = Episode()
        ep.pick_up()
        time = ep.previous['time'] + 1/120
        substep = snapshot(time, OVER_BIN, cylinder=[-0.2, 0.08, 0.787, 1, 0, 0, 0])
        substep['sampleTime'] = substep.pop('time')
        substep['physicsStep'] = round(time * 120)
        ep.step(SEATED, [support()], samples=[substep])
        self.assertFalse(ep.settle()['success'])
        self.assertTrue(ep.result['details']['distractorViolation'])

    def test_contact_stream_missing(self):
        ep = Episode()
        ep.pick_up()
        for _ in range(12):
            result = ep.step(SEATED, [support()], drop=('contacts_headers',))
        self.assertIsNone(result['success'])
        self.assertIsNone(result['reward'])

    def test_unknown_contact_partner(self):
        ep = Episode()
        ep.pick_up()
        ep.context['contactActorPaths']['contacts_headers'] = ACTORS[:-2]
        result = ep.settle(contacts=[support(), (AGENT, 2, [0.28, 0, 0.80])])
        ep.context['contactActorPaths']['contacts_headers'] = ACTORS
        self.assertIsNone(result['success'])

    def test_unstable_drift_despite_zero_velocity(self):
        ep = Episode()
        ep.pick_up()
        for i in range(12):
            cube = [0.25 + 0.004 * i, 0, 0.786, 1, 0, 0, 0]
            ep.step(cube, [support(cube)])
        self.assertFalse(ep.result['success'])

    def test_brief_support_then_no_support(self):
        ep = Episode()
        ep.pick_up()
        ep.step(SEATED, [support()])
        self.assertFalse(ep.settle(contacts=[])['success'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
