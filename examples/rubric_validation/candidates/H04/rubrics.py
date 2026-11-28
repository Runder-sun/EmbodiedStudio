"""评分 H04：拾起绿色方块，放入收纳盒并稳定释放，圆柱全程不移位。"""
from itertools import product
import math

import numpy as np
from runtime.rubric_helpers import (
    truth_snapshot, load_array, quat_angle_rad, update_pose_window,
    resolve_contact_paths, external_agent_paths, contact_pairs, has_external_contact,
)

# 未提供自定义参数时，使用冻结场景的同一份几何和接触索引。
DEFAULTS = {
    'objectPaths': {name: '/World/' + name for name in
                    ('table', 'mat', 'green_cube', 'distractor_cyl', 'target_bin')},
    'cubeLocalMin': [-0.03, -0.03, -0.03],
    'cubeLocalMax': [0.03, 0.03, 0.03],
    'matTopZ': 0.756,
    'binPose': [0.28, 0, 0.75, 1, 0, 0, 0],
    'binInteriorMin': [-0.122, -0.117, 0.006],
    'binInteriorMax': [0.122, 0.117, 0.035],
    'contactActorPaths': [
        '/World/distractor_cyl', '/World/distractor_cyl/shape_0',
        '/World/green_cube', '/World/green_cube/shape_0', '/World/mat/shape_0',
        '/World/table/shape_0', '/World/target_bin/shape_0',
        '/World/target_bin/shape_1', '/World/target_bin/shape_2',
        '/World/target_bin/shape_3', '/World/target_bin/shape_4',
    ],
}

GEOMETRY_TOL_M = 0.004
LIFT_CLEARANCE_M = 0.008
DISTRACTOR_TRANSLATION_M = 0.008
DISTRACTOR_ROTATION_RAD = 0.12
STABLE_DURATION_S = 0.35
STABLE_WINDOW_S = 0.50
STABLE_TRANSLATION_M = 0.004
STABLE_ROTATION_RAD = 0.10
CONTACT_GAP_S = 0.12
LINEAR_SPEED_MAX = 0.15
ANGULAR_SPEED_MAX = 1.5


def _parameters(task):
    custom = task.get('parameters') if isinstance(task, dict) else getattr(task, 'parameters', None)
    if custom is not None and not isinstance(custom, dict):
        custom = vars(custom)
    return {**DEFAULTS, **(custom or {})}


def _vector(streams, key, size):
    if key not in streams or streams[key] is None:
        return None
    value = load_array(streams[key]).astype(float)
    if value.shape != (size,) or not np.isfinite(value).all():
        return None
    if size == 7 and not np.any(value[3:]):
        return None
    return value


def _rotation(quaternion):
    w, x, y, z = quaternion / np.linalg.norm(quaternion)
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z), 2*(x*z + w*y)],
        [2*(x*y + w*z), 1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y), 2*(y*z + w*x), 1 - 2*(x*x + y*y)],
    ])


def _geometry(pose, params):
    # 方块为冻结长方体；以实际 wxyz 转换全部八个角点。
    corners = np.array(list(product(*zip(params['cubeLocalMin'], params['cubeLocalMax']))))
    world = corners @ _rotation(pose[3:]).T + pose[:3]
    bin_pose = np.asarray(params['binPose'], dtype=float)
    bin_rotation = _rotation(bin_pose[3:])
    local = (world - bin_pose[:3]) @ bin_rotation
    center = (pose[:3] - bin_pose[:3]) @ bin_rotation
    lower = np.asarray(params['binInteriorMin'])
    upper = np.asarray(params['binInteriorMax'])

    # 盒沿低于方块高度。约束盒沿以下的截面，允许上部自然高出盒沿。
    rim = upper[2]
    below_rim = [point for point in local if point[2] <= rim]
    for i, first in enumerate(local):
        for j in range(i + 1, len(local)):
            # product 的八点顺序中，索引仅相差一个二进制位即为棱。
            if (i ^ j) not in (1, 2, 4):
                continue
            second = local[j]
            if (first[2] - rim) * (second[2] - rim) < 0:
                fraction = (rim - first[2]) / (second[2] - first[2])
                below_rim.append(first + fraction * (second - first))
    bottom = float(local[:, 2].min())
    on_floor = abs(bottom - lower[2]) <= GEOMETRY_TOL_M
    inside = bool(below_rim and on_floor and
                  np.all(center[:2] >= lower[:2] - GEOMETRY_TOL_M) and
                  np.all(center[:2] <= upper[:2] + GEOMETRY_TOL_M) and
                  np.all(np.asarray(below_rim)[:, :2] >= lower[:2] - GEOMETRY_TOL_M) and
                  np.all(np.asarray(below_rim)[:, :2] <= upper[:2] + GEOMETRY_TOL_M))
    return float(world[:, 2].min()), inside, bottom


def _matches(path, root):
    return path is not None and (path == root or path.startswith(root + '/'))


def _side(pair, index, roots):
    actor, collider = pair['actor' + index], pair['collider' + index]
    for root in roots:
        if _matches(actor, root) or _matches(collider, root):
            return root
    return actor or collider


def _contacts(sample, paths, external, params):
    streams = sample['streams']
    if streams.get('contacts_headers') is None:
        return False, False, False, False
    roots = list(params['objectPaths'].values())
    cube = params['objectPaths']['green_cube']
    bin_path = params['objectPaths']['target_bin']
    pairs = contact_pairs(
        sample, paths,
        points_key='contacts_points' if streams.get('contacts_points') is not None else None,
        impulses_key='contacts_impulses' if streams.get('contacts_impulses') is not None else None,
    )
    active = []
    floor_support = False
    ambiguous = False
    scene_contact = False
    for pair in pairs:
        first, second = (_side(pair, i, roots) for i in ('0', '1'))
        if first is None or second is None:
            ambiguous = True
            continue
        if cube not in (first, second):
            continue
        other = second if first == cube else first
        active.append((first, second))
        scene_contact |= other in roots
        if other != bin_path:
            continue
        # 冻结凸包中 shape_0 为盒底。若仅报告盒体路径，则用接触点核实底面。
        other_index = '1' if first == cube else '0'
        collider = pair['collider' + other_index]
        actor = pair['actor' + other_index]
        floor_path = bin_path + '/shape_0'
        floor_collider = _matches(collider, floor_path) or _matches(actor, floor_path)
        generic_bin = collider in (None, bin_path) and actor == bin_path
        points = pair['points']
        if points is not None and len(points):
            bin_pose = np.asarray(params['binPose'], dtype=float)
            local = (points - bin_pose[:3]) @ _rotation(bin_pose[3:])
            lo, hi = np.asarray(params['binInteriorMin']), np.asarray(params['binInteriorMax'])
            near_floor = (np.isfinite(local).all(axis=1) &
                          (np.abs(local[:, 2] - lo[2]) <= 2 * GEOMETRY_TOL_M) &
                          np.all(local[:, :2] >= lo[:2] - GEOMETRY_TOL_M, axis=1) &
                          np.all(local[:, :2] <= hi[:2] + GEOMETRY_TOL_M, axis=1))
            floor_support |= bool((floor_collider or generic_bin) and near_floor.any())
        elif floor_collider and not pair['unknownIndex']:
            # 底板的明确碰撞对与落座几何共同构成支撑证据。
            floor_support = True
    touching = has_external_contact(active, [cube], external)
    return not ambiguous, touching, floor_support, scene_contact


def _sample_time(sample):
    return float(sample['sampleTime'] if 'sampleTime' in sample else sample['time'])


def _initial_state(snapshot):
    streams = snapshot['streams']
    baseline = _vector(streams, 'distractor_cyl_pose', 7)
    return {
        'distractorInitial': None if baseline is None else baseline.tolist(),
        'distractorTranslationM': 0.0, 'distractorRotationRad': 0.0,
        'distractorViolation': False, 'historyIncomplete': baseline is None,
        'pickedUp': False,
        'stableWindow': [], 'supportFirstS': None, 'supportLastS': None,
        'supportCount': 0,
    }


def _advance(sample, state, params, paths, external):
    t = _sample_time(sample)
    streams = sample['streams']
    distractor = _vector(streams, 'distractor_cyl_pose', 7)
    initial = state['distractorInitial']
    if distractor is None or initial is None:
        state['historyIncomplete'] = True
    else:
        state['distractorTranslationM'] = max(state['distractorTranslationM'],
                                              math.dist(initial[:3], distractor[:3]))
        state['distractorRotationRad'] = max(state['distractorRotationRad'],
                                            quat_angle_rad(initial[3:], distractor[3:]))
        state['distractorViolation'] |= (state['distractorTranslationM'] > DISTRACTOR_TRANSLATION_M or
                                         state['distractorRotationRad'] > DISTRACTOR_ROTATION_RAD)

    pose = _vector(streams, 'green_cube_pose', 7)
    velocity = _vector(streams, 'green_cube_velocity', 6)
    contact_known, touching, floor_support, scene_contact = _contacts(sample, paths, external, params)
    inside = None
    bottom = None
    if pose is not None:
        world_bottom, inside, bottom = _geometry(pose, params)
        if (world_bottom > params['matTopZ'] + LIFT_CLEARANCE_M and not inside and
                contact_known and touching and not scene_contact):
            state['pickedUp'] = True

    speed_ok = (velocity is not None and np.linalg.norm(velocity[:3]) <= LINEAR_SPEED_MAX and
                np.linalg.norm(velocity[3:]) <= ANGULAR_SPEED_MAX)
    candidate = bool(state['pickedUp'] and inside and speed_ok and contact_known and not touching)
    last_support = state['supportLastS']
    if not candidate or (last_support is not None and t - last_support > CONTACT_GAP_S):
        state['stableWindow'] = []
        state['supportFirstS'] = state['supportLastS'] = None
        state['supportCount'] = 0
    if candidate and floor_support:
        if state['supportFirstS'] is None:
            state['supportFirstS'] = t
        if state['supportLastS'] != t:
            state['supportCount'] += 1
        state['supportLastS'] = t
    window_active = candidate and state['supportLastS'] is not None
    state['stableWindow'], metrics = update_pose_window(
        state['stableWindow'], t, {'green_cube': pose}, STABLE_WINDOW_S, active=window_active)
    stable = (window_active and metrics['durationS'] >= STABLE_DURATION_S - 1e-9 and
              metrics['sampleCount'] >= 3 and metrics['maxTranslationM'] <= STABLE_TRANSLATION_M and
              metrics['maxRotationRad'] <= STABLE_ROTATION_RAD and state['supportCount'] >= 2 and
              floor_support and t - state['supportFirstS'] >= STABLE_DURATION_S - 1e-9)
    known = pose is not None and velocity is not None and contact_known and not state['historyIncomplete']
    success = False if state['distractorViolation'] else (bool(stable) if known else None)
    return success, {
        'pickedUp': state['pickedUp'], 'insideBin': inside, 'cubeBottomBinZ': bottom,
        'floorSupport': floor_support if contact_known else None,
        'externalContact': touching if contact_known else None,
        'stable': bool(stable) if known else None, 'stability': metrics,
        'distractorTranslationM': state['distractorTranslationM'],
        'distractorRotationRad': state['distractorRotationRad'],
        'distractorViolation': state['distractorViolation'],
        'historyIncomplete': state['historyIncomplete'],
    }


def evaluate(task, facts, state):
    params = _parameters(task)
    current = truth_snapshot(facts)
    if facts['phase'] == 'reset':
        state = _initial_state(current)
        return {'state': state, 'result': {'success': None if state['historyIncomplete'] else False,
                                          'terminated': False, 'reward': None if state['historyIncomplete'] else 0.0,
                                          'details': {'pickedUp': False}}}
    if state is None:
        state = _initial_state(current)
        state['historyIncomplete'] = True
    else:
        state = dict(state)
    paths = resolve_contact_paths(facts, params, 'contacts_headers')
    roots = params['objectPaths'].values()
    external = external_agent_paths(facts) | {
        path for path in paths if not any(_matches(path, root) for root in roots)
    }
    # 120 Hz 子步可捕捉控制周期内圆柱移位后复原、短暂夹持等事件。
    samples = list(facts.get('physicalSamples') or [])
    for sample in samples:
        _advance(sample, state, params, paths, external)
    success, details = _advance(current, state, params, paths, external)
    return {'state': state, 'result': {'success': success,
                                      'terminated': success is True or state['distractorViolation'],
                                      'reward': None if success is None else float(success),
                                      'details': details}}
