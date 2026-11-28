"""Read-only, task-independent helpers for generated rubrics."""
from collections import defaultdict, deque
import math
from pathlib import Path

import numpy as np


def load_array(value) -> np.ndarray:
    if isinstance(value, dict) and 'ref' in value:
        ref = value['ref']
        if not isinstance(ref, str) or Path(ref).is_absolute() or '..' in Path(ref).parts:
            raise ValueError('array reference must be a relative path without parent traversal')
        array = np.load(ref, allow_pickle=False)
        if not isinstance(array, np.ndarray):
            array.close()
            raise ValueError('array reference must contain one NPY array')
        array.flags.writeable = False
        return array
    return np.asarray(value)


def truth_snapshot(facts) -> dict:
    """Return the committed truth snapshot (`{'time', 'streams', ...}`) for reset or transition facts."""
    if facts.get('phase') == 'reset':
        snapshot = facts['initialSnapshot']
        if isinstance(snapshot, dict) and isinstance(snapshot.get('truth'), dict):
            return snapshot['truth']
        return snapshot
    return facts['truthAfter']


def _unit_quaternion(value):
    q = np.asarray(value, dtype=float)
    if q.shape != (4,) or not np.isfinite(q).all():
        raise ValueError('expected four finite wxyz quaternion components')
    scale = np.max(np.abs(q))
    if scale == 0:
        raise ValueError('quaternion has zero norm')
    q = q / scale
    return q / np.linalg.norm(q)


def quat_angle_rad(q1, q2) -> float:
    first = _unit_quaternion(q1)
    second = _unit_quaternion(q2)
    if np.array_equal(first, second) or np.array_equal(first, -second):
        return 0.0
    dot = abs(float(np.dot(first, second)))
    return 2.0 * math.acos(min(1.0, dot))


def _pose_values(poses):
    result = {}
    for body, value in poses.items():
        pose = np.asarray(value, dtype=float)
        if pose.shape != (7,) or not np.isfinite(pose).all() or not np.any(pose[3:]):
            raise ValueError('expected a finite xyz and nonzero wxyz pose for ' + body)
        result[body] = pose.tolist()
    return result


def update_pose_window(window, time_s, poses, max_window_s, *, active=True) -> tuple[list[dict], dict]:
    metrics = {'durationS': 0.0, 'sampleCount': 0, 'maxTranslationM': 0.0,
               'maxRotationRad': 0.0, 'perBody': {}}
    if not active:
        return [], metrics

    time_s, max_window_s = float(time_s), float(max_window_s)
    if not math.isfinite(time_s) or not math.isfinite(max_window_s) or max_window_s < 0:
        raise ValueError('expected finite time and nonnegative finite window duration')
    if window and time_s < float(window[-1]['t']):
        raise ValueError('pose window time must be nondecreasing')
    new_window = []
    for row in window or []:
        t = float(row['t'])
        if not math.isfinite(t):
            raise ValueError('pose window contains nonfinite time')
        if time_s - t <= max_window_s + 1e-9:
            new_window.append({'t': t, 'poses': _pose_values(row['poses'])})
    new_window.append({'t': time_s, 'poses': _pose_values(poses)})

    ref = new_window[0]['poses']
    for body in poses:
        translation, rotation = 0.0, 0.0
        for row in new_window:
            if body not in row['poses']:
                raise ValueError('pose window is missing body ' + body)
            value = row['poses'][body]
            translation = max(translation, math.dist(ref[body][:3], value[:3]))
            rotation = max(rotation, quat_angle_rad(ref[body][3:], value[3:]))
        if not math.isfinite(translation):
            raise ValueError('pose translation exceeds finite range')
        metrics['perBody'][body] = {'translationM': translation, 'rotationRad': rotation}
        metrics['maxTranslationM'] = max(metrics['maxTranslationM'], translation)
        metrics['maxRotationRad'] = max(metrics['maxRotationRad'], rotation)
    metrics['durationS'] = time_s - new_window[0]['t']
    metrics['sampleCount'] = len(new_window)
    return new_window, metrics


def resolve_contact_paths(facts, parameters=None, stream_name=None) -> list[str]:
    paths = facts.get('runtimeContext', {}).get('contactActorPaths', {})
    if paths:
        if stream_name is None:
            return list(paths[min(paths)])
        if stream_name in paths:
            return list(paths[stream_name])
    if not isinstance(parameters, dict):
        parameters = getattr(parameters, 'parameters', {})
    for key in ('contactActorPaths', 'contactPaths', 'actorPaths'):
        if key in parameters:
            return list(parameters[key])
    return []


def external_agent_paths(facts) -> set[str]:
    return set(facts.get('runtimeContext', {}).get('agentActorPaths', []))


def contact_pairs(sample, actor_paths, *, headers_key='contacts_headers', points_key=None,
                  impulses_key=None, min_impulse=0.0, include_lost=False) -> list[dict]:
    streams = sample.get('streams', sample)
    if headers_key not in streams:
        return []
    headers = load_array(streams[headers_key]).reshape((-1, 13))
    if not len(headers):
        return []
    points = load_array(streams[points_key]) if points_key in streams else None
    impulses = load_array(streams[impulses_key]) if impulses_key in streams else None
    result = []
    for row in headers:
        event = int(row[0])
        if not include_lost and event == 1:
            continue
        unknown = False
        paths = []
        for value in row[9:13]:
            index = int(value)
            if 0 <= index < len(actor_paths):
                paths.append(actor_paths[index])
            else:
                paths.append(None)
                unknown = True
        offset, count = int(row[7]), int(row[8])
        slices = []
        for array in (points, impulses):
            if array is None:
                slices.append(None)
            elif offset < 0 or count < 0 or offset + count > len(array):
                slices.append(None)
                unknown = True
            else:
                slices.append(array[offset:offset + count])
        pair_points, pair_impulses = slices
        max_impulse = 0.0
        if pair_impulses is not None and pair_impulses.size:
            max_impulse = float(np.linalg.norm(pair_impulses.astype(float), axis=1).max())
        if min_impulse > 0 and impulses_key is not None and max_impulse < min_impulse:
            continue
        result.append({'eventCode': event, 'actor0': paths[0], 'actor1': paths[1],
                       'collider0': paths[2], 'collider1': paths[3], 'points': pair_points,
                       'impulses': pair_impulses, 'maxImpulse': max_impulse, 'unknownIndex': unknown})
    return result


def _contact_edges(pairs):
    for pair in pairs:
        a, b = (pair['actor0'], pair['actor1']) if isinstance(pair, dict) else pair
        if a is not None and b is not None:
            yield a, b


def contact_connected_components(pairs, seeds, allowed=None) -> set[str]:
    visited = set(seeds)
    permitted = None if allowed is None else set(allowed) | visited
    neighbors = defaultdict(set)
    for a, b in _contact_edges(pairs):
        neighbors[a].add(b)
        neighbors[b].add(a)
    queue = deque(visited)
    while queue:
        for node in neighbors[queue.popleft()]:
            if node not in visited and (permitted is None or node in permitted):
                visited.add(node)
                queue.append(node)
    return visited


def has_external_contact(pairs, targets, external_paths) -> bool:
    targets, external_paths = tuple(targets), tuple(external_paths)

    def matches(path, roots):
        return any(path == root or path.startswith(root + '/') for root in roots)

    return any((matches(a, targets) and matches(b, external_paths)) or
               (matches(b, targets) and matches(a, external_paths))
               for a, b in _contact_edges(pairs))
