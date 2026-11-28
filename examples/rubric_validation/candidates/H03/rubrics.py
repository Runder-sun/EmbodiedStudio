import math
from itertools import combinations

import numpy as np
from runtime.rubric_helpers import (
    contact_pairs,
    load_array,
    quat_angle_rad,
    resolve_contact_paths,
    update_pose_window,
)


OBJECTS = ('notebook', 'sticky_box', 'cup')
EDGE_TOL = 0.002
CONTACT_TOL = 0.008
STABLE_WINDOW = 0.4


def _rotation(q):
    q = np.asarray(q, dtype=float)
    w, x, y, z = q / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y*y + z*z), 2 * (x*y - w*z), 2 * (x*z + w*y)],
        [2 * (x*y + w*z), 1 - 2 * (x*x + z*z), 2 * (y*z - w*x)],
        [2 * (x*z - w*y), 2 * (y*z + w*x), 1 - 2 * (x*x + y*y)],
    ])


def _hull(points):
    """Convex footprint of the transformed collision hull."""
    points = sorted(set(map(tuple, points)))

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def half(sequence):
        result = []
        for point in sequence:
            while len(result) >= 2 and cross(result[-2], result[-1], point) <= 0:
                result.pop()
            result.append(point)
        return result

    return np.asarray(half(points)[:-1] + half(reversed(points))[:-1])


def _disjoint(first, second):
    # Separating axes of the actual projected hulls permit touching edges and
    # rotation without imposing disjoint axis-aligned bounding rectangles.
    for polygon in (first, second):
        for edge in np.roll(polygon, -1, axis=0) - polygon:
            axis = np.array([-edge[1], edge[0]]) / np.linalg.norm(edge)
            a, b = first @ axis, second @ axis
            overlap = min(a.max(), b.max()) - max(a.min(), b.min())
            if overlap <= EDGE_TOL:
                return True
    return False


def _read(sample, key, size):
    value = sample.get('streams', {}).get(key)
    if value is None:
        return None
    array = np.asarray(load_array(value), dtype=float)
    if array.shape != (size,) or not np.isfinite(array).all():
        return None
    return array


def _sample_time(sample, rate):
    if sample.get('sampleTime') is not None:
        return float(sample['sampleTime'])
    if sample.get('physicsStep') is not None:
        return float(sample['physicsStep']) / rate
    return None


def _matches(path, root):
    return isinstance(path, str) and (path == root or path.startswith(root + '/'))


def _table_contacts(sample, paths, object_paths, to_table, low, high):
    supported = set()
    for pair in contact_pairs(sample, paths, points_key='contacts_points',
                              impulses_key='contacts_impulses'):
        sides = ((pair['actor0'], pair['collider0']),
                 (pair['actor1'], pair['collider1']))
        points = pair['points']
        if points is None or not len(points):
            continue
        points = to_table(np.asarray(points, dtype=float))
        on_top = (np.abs(points[:, 2] - high[2]) <= CONTACT_TOL)
        on_top &= np.all(points[:, :2] >= low[:2] - EDGE_TOL, axis=1)
        on_top &= np.all(points[:, :2] <= high[:2] + EDGE_TOL, axis=1)
        if not np.any(on_top):
            continue
        for side, other in (sides, sides[::-1]):
            if any(_matches(path, object_paths['table']) for path in side):
                for name in OBJECTS:
                    if any(_matches(path, object_paths[name]) for path in other):
                        supported.add(name)
    return supported


def evaluate(task, facts, state):
    if facts['phase'] == 'reset':
        return {'state': {'window': [], 'support': {}},
                'result': {'success': None, 'terminated': False,
                           'reward': None, 'details': {}}}

    parameters = task.parameters
    geometry = parameters['geometry']
    object_paths = parameters['objectPaths']
    io = parameters['io']
    rate = io['clock']['physicsRateHz']
    table = geometry['table']
    table_pose = np.asarray(table['initialPose'], dtype=float)
    table_rotation = _rotation(table_pose[3:])
    low = np.asarray(table['localMin'], dtype=float)
    high = np.asarray(table['localMax'], dtype=float)

    def to_table(points):
        return (points - table_pose[:3]) @ table_rotation

    paths = resolve_contact_paths(facts, parameters, 'contacts_headers')
    if not paths:
        paths = io['streams']['contacts_headers']['actorPaths']
    context = facts.get('runtimeContext', {})
    has_agent = context.get('hasInstalledAgent', bool(io['ports']))

    state = state or {'window': [], 'support': {}}
    window = state['window']
    support = dict(state['support'])
    samples = list(facts.get('physicalSamples') or [])
    after = facts.get('truthAfter')
    if after is not None:
        after_time = _sample_time(after, rate)
        last_time = _sample_time(samples[-1], rate) if samples else None
        if not samples or (after_time is not None and last_time is not None
                           and after_time > last_time + 1e-9):
            samples.append(after)

    success = None
    details = {}
    for sample in samples:
        time_s = _sample_time(sample, rate)
        poses = {name: _read(sample, name + '_pose', 7) for name in OBJECTS}
        if time_s is None or not math.isfinite(time_s) or any(
            pose is None or not np.any(pose[3:]) for pose in poses.values()
        ):
            window, support = [], {}
            success, details = None, {'poseEvidence': None}
            continue

        centers, footprints, gaps, on_table = {}, {}, {}, {}
        observed = _table_contacts(sample, paths, object_paths, to_table, low, high)
        for name, pose in poses.items():
            rotation = _rotation(pose[3:])
            vertices = np.asarray(geometry[name]['localHullVertices'], dtype=float)
            vertices = to_table(vertices @ rotation.T + pose[:3])
            centers[name] = to_table(pose[:3])
            footprints[name] = _hull(vertices[:, :2])
            gaps[name] = float(vertices[:, 2].min() - high[2])
            # A stable partial overhang is allowed. These symmetric bodies
            # must have their projected center over the supporting surface.
            center_over_table = bool(np.all(centers[name][:2] >= low[:2] - EDGE_TOL)
                                     and np.all(centers[name][:2] <= high[:2] + EDGE_TOL))
            on_table[name] = center_over_table and abs(gaps[name]) <= CONTACT_TOL
            previous = support.get(name)
            if previous is not None and (
                math.dist(previous[:3], pose[:3]) > 0.006
                or quat_angle_rad(previous[3:], pose[3:]) > 0.10
            ):
                support.pop(name)
            if not on_table[name]:
                support.pop(name, None)
            elif name in observed:
                support[name] = pose.tolist()

        # Viewed from the user at -Y: near is -Y, right is +X and behind
        # is +Y. No narrow target coordinates or exact row alignment.
        front = bool(centers['notebook'][1] <= (low[1] + high[1]) / 2 + EDGE_TOL)
        right = bool(centers['sticky_box'][0] > centers['notebook'][0] + EDGE_TOL)
        behind = bool(centers['cup'][1] > centers['sticky_box'][1] + EDGE_TOL)
        separated = all(_disjoint(footprints[a], footprints[b])
                        for a, b in combinations(OBJECTS, 2))
        # The cup is a standing vessel; a cup lying on its cylindrical side
        # does not constitute a normal stable placement.
        cup_up = float(np.dot(_rotation(poses['cup'][3:])[:, 2], table_rotation[:, 2]))
        upright = cup_up >= math.cos(math.radians(15))
        layout = all(on_table.values()) and front and right and behind and separated and upright

        # Sleeping bodies need not emit contact reports every physics tick.
        # Preserve observed support while the pose remains compatible. In the
        # passive scene, sustained rest with the base at the actual tabletop
        # also establishes support within the geometric contact tolerance.
        supported = {name: (name in support or (not has_agent and abs(gaps[name]) <= EDGE_TOL))
                     for name in OBJECTS}
        if window and (time_s < window[-1]['t'] or time_s - window[-1]['t'] > 0.10):
            window = []
        window, drift = update_pose_window(window, time_s, poses, STABLE_WINDOW,
                                           active=layout)
        stable = (drift['durationS'] >= 0.30 - 1e-9
                  and drift['maxTranslationM'] <= 0.006
                  and drift['maxRotationRad'] <= 0.10)
        # Broad instantaneous guards supplement the pose envelope without
        # restarting the resting window for normal contact-solver chatter.
        velocities = [_read(sample, name + '_velocity', 6) for name in OBJECTS]
        speed_ok = None if any(v is None for v in velocities) else bool(all(
            np.linalg.norm(v[:3]) <= 0.12 and np.linalg.norm(v[3:]) <= 3.0
            for v in velocities
        ))
        if not layout or not stable or speed_ok is False:
            success = False
        elif not all(supported.values()) or speed_ok is None:
            success = None
        else:
            success = True
        details = {
            'notebookInFront': front, 'stickyBoxRightOfNotebook': right,
            'cupBehindStickyBox': behind, 'nonOverlapping': separated,
            'cupUpright': upright, 'onTable': on_table,
            'supportEstablished': supported, 'bottomGapM': gaps,
            'restDurationS': drift['durationS'],
            'maxTranslationM': drift['maxTranslationM'],
            'maxRotationRad': drift['maxRotationRad'],
            'restingSpeed': speed_ok, 'stablePose': stable,
        }

    return {'state': {'window': window, 'support': support},
            'result': {'success': success, 'terminated': success is True,
                       'reward': None if success is None else float(success), 'details': details}}
