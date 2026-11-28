import json
import math
import unittest
from types import SimpleNamespace

from rubrics import DEFAULTS, evaluate


class TrayRubricTests(unittest.TestCase):
    def setUp(self):
        self.p = DEFAULTS
        self.paths = self.p['contactActorPaths'] + ['/World/UnexpectedManipulator/finger']
        self.names = {n: self.p['objectPaths'][n] for n in ('tray', 'cup', 'bowl')}
        self.names.update(table='/World/Table/E_body_1', hand=self.paths[-1])
        self.context = {'schema': 'sceneagent-rubric-context-v1',
                        'contactActorPaths': {'contact_headers': self.paths},
                        'agentActorPaths': [], 'agentRobots': [], 'hasInstalledAgent': False}
        self.task = SimpleNamespace(parameters={})
        self.t = 0.0
        self.last = self.snapshot(-.37, .7987, [('tray', 'table'), ('tray', 'cup'), ('tray', 'bowl')])
        self.state = evaluate(self.task, {'phase': 'reset', 'runtimeContext': self.context,
            'initialSnapshot': {'observation': {'time': 0.0, 'streams': {}}, 'truth': self.last}}, None)['state']

    def snapshot(self, x, z, contacts, y=-.14, jitter=0, cargo_shift=None, yaw=0):
        streams = {}
        c, s = math.cos(yaw), math.sin(yaw)
        for n in ('tray', 'cup', 'bowl'):
            pose = self.p['initialPoses'][n].copy()
            dx, dy = pose[0]+.37, pose[1]+.14
            pose[0], pose[1], pose[2] = x+c*dx-s*dy, y+s*dx+c*dy, pose[2]+z-.7987
            a, b = math.cos(yaw/2), math.sin(yaw/2)
            pose[3], pose[6] = a*pose[3]-b*pose[6], a*pose[6]+b*pose[3]
            if cargo_shift and n in cargo_shift:
                for i, v in enumerate(cargo_shift[n]):
                    pose[i] += v
            streams[n+'_pose'] = pose
            streams[n+'_velocity'] = [0, 0, 0, 0, 0, jitter]
        headers, points, impulses = [], [], []
        for a, b, *event in contacts:
            i, j = self.paths.index(self.names[a]), self.paths.index(self.names[b])
            headers.append([event[0] if event else 2, 0, 0, 0, 0, 0, 0, len(points), 1, i, j, i, j])
            if 'table' in (a,b):
                points.append([x, y, self.p['tabletopBounds'][1][2]])
            elif {a,b} == {'cup','bowl'}:
                cp = streams['cup_pose']
                points.append([cp[0]+.04, cp[1], cp[2]+.05])
            else:
                load = next((n for n in (a,b) if n in ('cup','bowl')), None)
                pos = streams[load+'_pose'] if load else [x,y,z]
                points.append([pos[0],pos[1],z+.0214])
            impulses.append([0, 0, .02])
        streams.update(contact_headers=headers, contact_points=points, contact_impulses=impulses)
        return {'time': self.t, 'streams': streams}

    def step(self, x, z, contacts, dt=.05, substeps=None, **kwargs):
        self.t += dt
        current = self.snapshot(x, z, contacts, **kwargs)
        facts = {'phase': 'transition', 'runtimeContext': self.context,
                 'observation': {'time': self.last['time'], 'streams': {}},
                 'nextObservation': {'time': self.t, 'streams': {}},
                 'targetAction': {}, 'executedAction': {},
                 'truthBefore': self.last, 'truthAfter': current,
                 'physicalSamples': substeps or []}
        response = evaluate(self.task, facts, self.state)
        self.state, self.last = response['state'], current
        json.dumps(response, allow_nan=False)
        return response['result']

    def carry(self, grasp=False, chain=False, x=.27, yaw=0):
        cargo = [('tray', 'cup'), ('cup', 'bowl')] if chain else [('tray', 'cup'), ('tray', 'bowl')]
        if chain:
            cargo += [('tray', 'bowl', 1)]
        if grasp:
            cargo += [('tray','hand')]
        shift = {'bowl':[-.18,-.05,.085]} if chain else None
        self.step(-.37, .90, cargo, yaw=yaw, cargo_shift=shift)
        self.step(-.13, .90, cargo, yaw=yaw, cargo_shift=shift)
        return self.step(x, .90, cargo, yaw=yaw, cargo_shift=shift)

    def settle(self, x=.27, contacts=None, **kwargs):
        if contacts is None:
            contacts = [('tray','table'), ('tray','cup'), ('tray','bowl')]
        for i in range(15):
            result = self.step(x, .795301473, contacts, **kwargs)
        return result

    def test_standard(self):
        self.carry()
        self.assertTrue(self.settle()['success'])

    def test_solver_chatter_and_micro_motion(self):
        self.carry()
        for i in range(15):
            result = self.step(.27+(-1)**i*.001, .796, [('tray','table'),('tray','cup'),('tray','bowl')],
                               jitter=.2+.3*(i%2), yaw=(-1)**i*.007)
        self.assertTrue(result['success'])

    def test_other_side_boundary_and_rotation(self):
        self.task = {'parameters': self.p}
        self.carry(x=.39, yaw=1.0)
        self.assertTrue(self.settle(x=.39, y=-.10, yaw=1.0)['success'])

    def test_cargo_can_slide(self):
        self.carry()
        self.assertTrue(self.settle(cargo_shift={'cup': [-.035,.015,0], 'bowl':[.035,0,0]})['success'])

    def test_contact_chain(self):
        self.carry(chain=True)
        self.assertTrue(self.settle(contacts=[('tray','table'),('tray','cup'),('cup','bowl')],
                                    cargo_shift={'bowl':[-.18,-.05,.085]})['success'])

    def test_external_release_unknown_robot_name(self):
        self.carry(grasp=True)
        self.step(.27, .795301473, [('tray','table'),('tray','cup'),('tray','bowl'),('tray','hand',1)])
        self.assertTrue(self.settle()['success'])

    def test_named_agent_release(self):
        self.context['agentActorPaths'] = [self.names['hand']]
        self.context['hasInstalledAgent'] = True
        self.carry(grasp=True)
        self.step(.27, .795301473, [('tray','table'),('tray','hand',1)])
        self.assertTrue(self.settle()['success'])

    def test_still_held(self):
        self.carry(grasp=True)
        self.assertIsNot(self.settle(contacts=[('tray','table'),('tray','cup'),('tray','bowl'),('tray','hand')])['success'], True)

    def test_empty_report_does_not_release(self):
        self.carry(grasp=True)
        self.assertIsNot(self.settle()['success'], True)

    def test_unverified_table_support(self):
        self.carry()
        self.assertIsNot(self.settle(contacts=[('tray','cup'),('tray','bowl')])['success'], True)

    def test_slide_only_same_end(self):
        self.step(-.13, .7987, [('tray','table'),('tray','cup'),('tray','bowl')])
        self.assertIsNot(self.settle()['success'], True)

    def test_slide_then_lift_at_destination(self):
        self.step(.27, .7987, [('tray','table'),('tray','cup'),('tray','bowl')])
        self.step(.27, .90, [('tray','cup'),('tray','bowl')])
        self.assertIsNot(self.settle()['success'], True)

    def test_slide_across_then_lift_and_move_further(self):
        self.step(.10, .7987, [('tray','table'),('tray','cup'),('tray','bowl')])
        self.step(.10, .90, [('tray','cup'),('tray','bowl')])
        self.step(.27, .90, [('tray','cup'),('tray','bowl')])
        self.assertIsNot(self.settle()['success'], True)

    def test_frozen_paths_without_runtime_context(self):
        self.context = {}
        self.carry()
        self.assertTrue(self.settle()['success'])

    def test_fall_then_restore(self):
        self.carry()
        first = self.step(.27, .90, [('tray','cup')], cargo_shift={'bowl':[.35,0,0]})
        self.assertFalse(first['success'])
        self.assertFalse(self.settle()['success'])

    def test_substep_fall_then_restore(self):
        self.carry()
        t = self.t
        bad = self.snapshot(.27, .90, [('tray','cup')], cargo_shift={'bowl':[.35,0,0]})
        bad['sampleTime'] = t+.01
        self.assertFalse(self.step(.27,.90,[('tray','cup'),('tray','bowl')], substeps=[bad])['success'])

    def test_no_transport_support_chain_via_table(self):
        cargo = [('tray','cup',1),('tray','bowl',1),('tray','table'),('cup','table'),('bowl','table')]
        self.step(-.37,.90,cargo,dt=.2)
        self.step(.27,.90,cargo,dt=.2)
        self.assertIsNot(self.settle()['success'], True)

    def test_wrong_side(self):
        self.carry()
        self.assertIsNot(self.settle(x=-.37)['success'], True)

    def test_over_edge(self):
        self.carry()
        self.assertIsNot(self.settle(x=.70)['success'], True)

    def test_airborne_final(self):
        self.carry()
        for _ in range(15):
            result = self.step(.27,.90,[('tray','cup'),('tray','bowl'),('tray','table')])
        self.assertIsNot(result['success'], True)

    def test_drifting_final(self):
        self.carry()
        for i in range(15):
            result = self.step(.15+i*.008,.7953,[('tray','table'),('tray','cup'),('tray','bowl')])
        self.assertIsNot(result['success'], True)

    def test_zero_impulse_not_support(self):
        self.carry()
        original = self.snapshot
        def zero_support(*args, **kwargs):
            sample = original(*args, **kwargs)
            sample['streams']['contact_impulses'] = [[0, 0, 0]] * len(sample['streams']['contact_headers'])
            return sample
        self.snapshot = zero_support
        self.assertIsNot(self.settle()['success'], True)

    def test_missing_truth(self):
        self.carry()
        self.assertIsNone(evaluate(self.task, {'phase':'transition','truthAfter':{'time':self.t+.05,'streams': {}}},self.state)['result']['success'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
