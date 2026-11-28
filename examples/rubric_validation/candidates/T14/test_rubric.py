"""Independent synthetic truth-contract tests, not physical execution evidence."""
import copy
import json
import math
from types import SimpleNamespace
import unittest

from rubrics import evaluate

with open('input.json', encoding='utf-8') as file:
    INPUT = json.load(file)

NAMES = [f'debris_{i}' for i in range(8)]
BODIES = ['brush', 'dustpan'] + NAMES
OBJECTS = INPUT['objectPaths']
BASE_PATHS = INPUT['io']['streams']['contacts_headers']['actorPaths']
EXTERNAL = '/World/UnspecifiedManipulator/gripper'
TABLE = '/World/TableCollision_slab'
PAN = OBJECTS['dustpan']
BRUSH = OBJECTS['brush']


class Episode:
    def __init__(self, task=None, runtime=True, external=False):
        self.task = task if task is not None else {'parameters': {}}
        self.paths = BASE_PATHS + ([EXTERNAL] if external else [])
        self.context = {'contactActorPaths': {'contacts_headers': self.paths}, 'agentActorPaths': []} if runtime else None
        self.poses = {n: INPUT['geometry'][n]['initialPose'][:] for n in BODIES}
        self.time = 0.0
        self.before = self.snapshot([])
        facts = {'phase': 'reset', 'initialSnapshot': {
            'observation': {'time': 0.0, 'streams': {}}, 'truth': self.before}}
        self.state = None
        self.result = self.evaluate(facts)

    def snapshot(self, contacts, velocity=None, t=None):
        streams = {n + '_pose': self.poses[n][:] for n in BODIES}
        streams.update({n + '_velocity': [0.0]*6 for n in BODIES})
        for n, v in (velocity or {}).items():
            streams[n + '_velocity'] = v
        headers, points, impulses = [], [], []
        for item in contacts:
            a, b = item[:2]
            event = item[2] if len(item) > 2 else 2
            i, j = self.paths.index(a), self.paths.index(b)
            target = next((n for n in NAMES if OBJECTS[n] in (a, b)), None)
            point = self.poses[target][:3] if target else self.poses['brush'][:3]
            count = int(event != 1)
            headers.append([event, i+1, j+1, i+1, j+1, 0, 0, len(points), count, i, j, i, j])
            if count:
                points.append(point[:2] + [point[2] - 0.004])
                impulses.append([0.0, 0.0, 0.0001])
        streams.update(contacts_headers=headers, contacts_points=points, contacts_impulses=impulses)
        return {'time': self.time if t is None else t, 'streams': streams}

    def evaluate(self, facts):
        if self.context is not None:
            facts['runtimeContext'] = self.context
        response = evaluate(self.task, facts, self.state)
        # The grader must be replayable with finite JSON-only private state.
        self.state = json.loads(json.dumps(response['state'], allow_nan=False))
        self.result = response['result']
        json.dumps(self.result, allow_nan=False)
        return self.result

    def step(self, contacts=(), velocity=None, dt=0.05, physical=None):
        self.time += dt
        after = self.snapshot(contacts, velocity)
        facts = {'phase': 'transition', 'observation': {'time': self.before['time'], 'streams': {}},
                 'nextObservation': {'time': self.time, 'streams': {}}, 'targetAction': {},
                 'executedAction': {}, 'truthBefore': self.before, 'truthAfter': after,
                 'physicalSamples': physical or []}
        result = self.evaluate(facts)
        self.before = after
        return result

    def collect(self, chain=False, variant=False, omit=(), false_support=False):
        # Valid relative placements within the frozen tray floor, not its handle.
        positions = [(x, y) for y in (-0.11, -0.055) for x in (-0.06, -0.02, 0.02, 0.06)]
        if variant:
            self.poses['dustpan'] = [-0.10, 0.05, 0.7679426, math.sqrt(0.5), 0, 0, math.sqrt(0.5)]
            positions[0] = (-0.074, -0.124)
            self.step()
        start = 0
        if chain:
            # First bring debris_0 directly behind debris_1 on the tabletop.
            # Then push the pair together: debris_1 only receives force through debris_0.
            rear, front = NAMES[:2]
            self.poses[rear][:2] = [self.poses[front][0], self.poses[front][1] - 0.014]
            self.poses['brush'][:2] = [self.poses[rear][0], self.poses[rear][1] - 0.025]
            self.step([(BRUSH, OBJECTS[rear])])
            before = {n: self.poses[n][:3] for n in (rear, front)}
            positions[0], positions[1] = (-0.06, -0.12), (-0.06, -0.106)
            for fraction in (0.25, 0.5, 0.75, 1.0):
                for i, n in enumerate((rear, front)):
                    x, y = positions[i]
                    p = self.poses['dustpan']
                    dest = [p[0]+x, p[1]+y, p[2]-0.0234-INPUT['geometry'][n]['localMin'][2]]
                    self.poses[n][:3] = [a+(b-a)*fraction for a, b in zip(before[n], dest)]
                self.poses['brush'][:2] = [self.poses[rear][0], self.poses[rear][1] - 0.025]
                edges = [(BRUSH, OBJECTS[rear]), (OBJECTS[rear], OBJECTS[front])]
                if fraction == 1.0:
                    edges += [(PAN, OBJECTS[n]) for n in (rear, front)]
                self.step(edges)
            start = 2
        for k, n in enumerate(NAMES):
            if k < start:
                continue
            x, y = positions[k]
            if variant:
                x, y = -y, x
            p = self.poses['dustpan']
            bottom = INPUT['geometry'][n]['localMin'][2]
            dest = [p[0]+x, p[1]+y, p[2]-0.0234-bottom]
            old = self.poses[n][:3]
            # A tool-driven path on the table with approach, then entry/settling.
            for fraction in (0.25, 0.5, 0.75, 1.0):
                self.poses[n][:3] = [a+(b-a)*fraction for a, b in zip(old, dest)]
                self.poses['brush'][:3] = [self.poses[n][0]-0.02, self.poses[n][1], 0.785]
                edges = []
                if n not in omit:
                    edges = [(BRUSH, OBJECTS[n])]
                support = [(PAN, OBJECTS[m]) for m in NAMES[:k]]
                if fraction == 1.0 and not false_support:
                    support += [(PAN, OBJECTS[n])]
                self.step(edges + support, dt=0.05)

    def settle(self, jitter=False, contact=True, extra=(), steps=8):
        base = copy.deepcopy(self.poses)
        for i in range(steps):
            v = {}
            if jitter:
                for n in NAMES:
                    self.poses[n][0] = base[n][0] + (0.0005 if i % 2 else -0.0005)
                    v[n] = [0.003, 0, 0, 0.2 + (i % 4)*0.1, 0, 0]
            edges = [(PAN, OBJECTS[n]) for n in NAMES] if contact else []
            result = self.step(edges + list(extra), v)
        return result


class RubricTests(unittest.TestCase):
    def test_standard_nested_reset_and_namespace(self):
        e = Episode(SimpleNamespace(parameters={}), runtime=False)
        self.assertIs(e.result['success'], False)
        self.assertFalse(e.result['terminated'])
        e.collect()
        r = e.settle()
        self.assertIs(r['success'], True, r)
        self.assertTrue(r['terminated'])
        self.assertEqual(r['reward'], 1.0)

    def test_stable_pose_with_solver_angular_jitter(self):
        e = Episode()
        e.collect()
        self.assertIs(e.settle(jitter=True)['success'], True)

    def test_rotated_moved_pan_and_boundary(self):
        e = Episode()
        e.collect(variant=True)
        self.assertIs(e.settle()['success'], True)

    def test_debris_contact_chain(self):
        e = Episode()
        e.collect(chain=True)
        self.assertIs(e.settle()['success'], True)

    def test_missing_tool_for_one_piece_same_end_state(self):
        e = Episode()
        e.collect(omit=('debris_4',))
        self.assertIsNot(e.settle()['success'], True)
        self.assertIn('debris_4', e.result['details']['unauthorizedMovement'])

    def test_table_contact_not_a_tool_chain(self):
        e = Episode()
        # Every piece touches the table; the common tabletop cannot transmit
        # credit from the brush to every independent body.
        edges = [(BRUSH, TABLE)] + [(TABLE, OBJECTS[n]) for n in NAMES]
        e.step(edges)
        e.collect(omit=NAMES)
        self.assertIsNot(e.settle()['success'], True)

    def test_unsupported_identical_poses(self):
        e = Episode()
        e.collect(false_support=True)
        # Discard support history by using an explicit lost event for every pair.
        e.step([(PAN, OBJECTS[n], 1) for n in NAMES])
        self.assertIsNone(e.settle(contact=False)['success'])

    def test_unknown_external_grip_persists_across_empty_reports(self):
        e = Episode(external=True)
        e.collect()
        e.step([(PAN, OBJECTS[n]) for n in NAMES] + [(EXTERNAL, OBJECTS['debris_0'])])
        self.assertIsNot(e.settle()['success'], True)
        self.assertTrue(e.result['details']['externalContacts'])

    def test_external_release_with_support(self):
        e = Episode(external=True)
        e.collect()
        e.step([(EXTERNAL, OBJECTS['debris_0'])])
        e.step([(EXTERNAL, OBJECTS['debris_0'], 1)])
        self.assertIs(e.settle()['success'], True)

    def test_unlisted_external_in_parameter_fallback(self):
        e = Episode({'parameters': {'contactActorPaths': BASE_PATHS + [EXTERNAL]}},
                    runtime=False, external=True)
        e.collect()
        e.step([(EXTERNAL, OBJECTS['debris_0'])])
        self.assertIsNot(e.settle()['success'], True)
        self.assertTrue(e.result['details']['externalContacts'])

    def test_missing_contact_arrays_cannot_complete(self):
        e = Episode()
        e.collect()
        for _ in range(8):
            e.time += 0.05
            after = e.snapshot([(PAN, OBJECTS[n]) for n in NAMES])
            del after['streams']['contacts_impulses']
            r = e.evaluate({'phase': 'transition', 'truthBefore': e.before,
                            'truthAfter': after, 'physicalSamples': [],
                            'observation': {}, 'nextObservation': {},
                            'targetAction': {}, 'executedAction': {}})
            e.before = after
        self.assertIsNone(r['success'])

    def test_held_pan_is_not_held_debris(self):
        e = Episode(external=True)
        e.collect()
        self.assertIs(e.settle(extra=[(EXTERNAL, PAN)])['success'], True)

    def test_unauthorized_motion_restored_in_physics_substep(self):
        e = Episode()
        original = e.poses['debris_2'][:]
        e.poses['debris_2'][0] += 0.1
        intermediate = e.snapshot([], t=0.025)
        intermediate['sampleTime'] = intermediate.pop('time')
        intermediate['physicsStep'] = 6
        e.poses['debris_2'] = original
        e.step(physical=[intermediate])
        e.collect()
        self.assertIsNot(e.settle()['success'], True)
        self.assertIn('debris_2', e.result['details']['unauthorizedMovement'])

    def test_contact_then_direct_placement_is_not_sweep(self):
        e = Episode()
        e.step([(BRUSH, OBJECTS[n]) for n in NAMES])
        e.collect(omit=NAMES)
        self.assertIsNot(e.settle()['success'], True)

    def test_lifting_with_brush_then_dumping_is_not_sweep(self):
        e = Episode()
        for n in NAMES:
            e.poses[n][2] += 0.2
        e.step([(BRUSH, OBJECTS[n]) for n in NAMES])
        e.collect()
        self.assertIsNot(e.settle()['success'], True)

    def test_piled_debris_supported_by_lower_piece(self):
        e = Episode()
        e.collect()
        lower, upper = NAMES[:2]
        e.poses[upper][:2] = e.poses[lower][:2]
        e.poses[upper][2] = (e.poses[lower][2] + INPUT['geometry'][lower]['localMax'][2]
                             - INPUT['geometry'][upper]['localMin'][2])
        e.step([(PAN, OBJECTS[upper], 1), (OBJECTS[lower], OBJECTS[upper])])
        for _ in range(8):
            r = e.step([(PAN, OBJECTS[n]) for n in NAMES if n != upper]
                       + [(OBJECTS[lower], OBJECTS[upper])])
        self.assertIs(r['success'], True, r)

    def test_handle_is_not_container(self):
        e = Episode()
        e.collect()
        e.poses['debris_0'][1] = e.poses['dustpan'][1] + 0.10
        self.assertIsNot(e.settle()['success'], True)
        self.assertNotIn('debris_0', e.result['details']['inside'])

    def test_airborne_with_side_contact_not_supported(self):
        e = Episode()
        e.collect()
        e.poses['debris_0'][2] += 0.025
        self.assertIsNot(e.settle()['success'], True)
        self.assertNotIn('debris_0', e.result['details']['supported'])

    def test_explicit_parameters(self):
        with open('task_parameters.json', encoding='utf-8') as file:
            params = json.load(file)
        e = Episode({'parameters': params})
        e.collect()
        self.assertIs(e.settle()['success'], True)

    def test_still_moving_not_stable(self):
        e = Episode()
        e.collect()
        for i in range(8):
            e.poses['debris_0'][0] = e.poses['dustpan'][0] + (-0.06 if i % 2 else -0.04)
            r = e.step([(PAN, OBJECTS[n]) for n in NAMES])
        self.assertIsNot(r['success'], True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
