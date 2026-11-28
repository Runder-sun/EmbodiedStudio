"""Score a tag hanging by its aperture from the finite stand peg."""

import math

import numpy as np

from runtime.rubric_helpers import contact_pairs, load_array


def rotation(pose):
    w, x, y, z = pose[3:] / np.linalg.norm(pose[3:])
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z), 2*(x*z + w*y)],
        [2*(x*y + w*z), 1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y), 2*(y*z + w*x), 1 - 2*(x*x + y*y)],
    ])


def under(path, root):
    return path is not None and (path == root or path.startswith(root + '/'))


def aperture_geometry(geometry):
    ring = geometry['tag_ring']
    vertices = np.asarray(ring['localHullVertices'], dtype=float)
    outer_radius = (ring['localMax'][0] - ring['localMin'][0]) / 2
    # The circular band is above the rectangular tag. Its upper half
    # exposes the inner boundary independently of the joined tag plate.
    center = np.array([0., 0., ring['localMax'][2] - outer_radius])
    upper = vertices[vertices[:, 2] >= center[2]] - center
    radius = float(np.min(np.linalg.norm(upper[:, [0, 2]], axis=1)))
    return center, radius


def threading(pose, geometry, center, radius):
    ring_rotation = rotation(pose)
    peg = geometry['peg']
    peg_pose = np.asarray(peg['initialPose'], dtype=float)
    peg_rotation = rotation(peg_pose)
    peg_local = np.asarray(peg['localHullVertices'], dtype=float)
    # Transform the actual finite cylindrical peg into the ring frame.
    peg_vertices = (peg_local @ peg_rotation.T + peg_pose[:3] - pose[:3]) @ ring_rotation - center
    axis = peg_rotation[:, 1] @ ring_rotation
    origin = (peg_pose[:3] - pose[:3]) @ ring_rotation - center
    if abs(axis[1]) < 1e-6:
        return False
    distance = -origin[1] / axis[1]
    crossing = origin + distance * axis
    tolerance = 0.003  # mesh discretization and contact solver penetration, in metres
    if np.linalg.norm(crossing[[0, 2]]) > radius + tolerance:
        return False
    # A shallow engagement at the end is permitted, but the peg still
    # has to reach the aperture, not merely approach its extension.
    lower, upper = peg['localMin'][1], peg['localMax'][1]
    if distance < lower - tolerance or distance > upper + tolerance:
        return False
    # Intersect all edges of the finite faceted cylinder with the aperture
    # mid-plane. This also handles tilted rings and clipped tip sections.
    end_a = peg_vertices[peg_local[:, 1] < (lower + upper)/2]
    end_b = peg_vertices[peg_local[:, 1] >= (lower + upper)/2]
    starts = np.concatenate((end_a, end_b, end_a))
    ends = np.concatenate((np.roll(end_a, -1, axis=0), np.roll(end_b, -1, axis=0), end_b))
    section = []
    for a, b in zip(starts, ends):
        if abs(a[1]) < 1e-8:
            section.append(a)
        if a[1] * b[1] < 0:
            section.append(a + (b - a) * (-a[1] / (b[1] - a[1])))
    if not section:
        return False
    section = np.asarray(section)
    return bool(np.max(np.linalg.norm(section[:, [0, 2]], axis=1)) <= radius + tolerance)


def contacts(sample, paths, object_paths, agent_paths, tag_height):
    streams = sample.get('streams', {})
    required = ('contacts_headers', 'contacts_points', 'contacts_impulses')
    if any(name not in streams or streams[name] is None for name in required):
        return None
    ring, peg = object_paths['tag_ring'], object_paths['peg']
    peg_impulse = other_impulse = 0.0
    agent_touch = unknown = False
    pairs = contact_pairs(sample, paths, points_key='contacts_points',
                          impulses_key='contacts_impulses')
    for pair in pairs:
        side_a = (pair['actor0'], pair['collider0'])
        side_b = (pair['actor1'], pair['collider1'])
        a_is_ring = any(under(path, ring) for path in side_a)
        b_is_ring = any(under(path, ring) for path in side_b)
        if a_is_ring and b_is_ring:
            continue
        if not (a_is_ring or b_is_ring):
            # This stream is filtered to the tag; an unresolved pair may
            # therefore obscure a competing supporting contact.
            unknown = True
            continue
        other = side_b if a_is_ring else side_a
        if not any(path is not None for path in other):
            unknown = True
            continue
        if any(under(path, root) for path in other for root in agent_paths):
            agent_touch = True
            continue
        points, impulses = pair['points'], pair['impulses']
        if points is None or impulses is None or not len(points) or not len(impulses):
            unknown = True
            continue
        if not np.isfinite(points).all() or not np.isfinite(impulses).all():
            unknown = True
            continue
        # The native contract does not assign a force-side convention to
        # these impulses. Their vertical magnitude is evidence of a load
        # transfer; the threading geometry identifies the supporting peg.
        if any(under(path, peg) for path in other):
            # A suspended tag transfers load through a contact above its
            # payload. A contact below the tag could instead be a perch.
            above_tag = points[:, 2] >= tag_height - 0.003
            peg_impulse += float(np.abs(impulses[above_tag, 2]).sum())
        else:
            other_impulse += float(np.abs(impulses[:, 2]).sum())
    return peg_impulse, other_impulse, agent_touch, unknown


def result(state, success, details):
    return {'state': state, 'result': {'success': success,
            'terminated': success is True, 'reward': None if success is None else float(success),
            'details': details}}


def sample_time(sample, rate):
    if sample.get('sampleTime') is not None:
        return float(sample['sampleTime'])
    if sample.get('physicsStep') is not None:
        return float(sample['physicsStep']) / rate
    return None


def evaluate(task, facts, state):
    parameters = task.parameters
    geometry = {role: parameters['geometry'][node] for role, node in task.bindings.items()}
    object_paths = {role: parameters['objectPaths'][node] for role, node in task.bindings.items()}
    io = parameters['io']
    paths = facts.get('runtimeContext', {}).get('contactActorPaths', {}).get('contacts_headers')
    if paths is None:
        paths = io['streams']['contacts_headers']['actorPaths']
    agent_paths = facts.get('runtimeContext', {}).get('agentActorPaths', [])
    rate = io['clock']['physicsRateHz']
    center, radius = aperture_geometry(geometry)
    if facts['phase'] == 'reset':
        return result({'window': []}, False, {'reason': 'awaiting physical suspension evidence'})

    # The rectangular label occupies the portion beneath the circular band.
    ring = geometry['tag_ring']
    tag_center = np.array([0., 0., (ring['localMin'][2] + center[2] - radius) / 2])

    # Require a short interval of physical engagement and actual peg load.
    # A swinging tag need not stop rotating or stay at a fixed axial position.
    duration = 0.20
    window = list((state or {}).get('window', []))
    samples = facts.get('physicalSamples') or [facts['truthAfter']]
    success = None
    details = {}
    for sample in samples:
        streams = sample.get('streams', {})
        time_s = sample_time(sample, rate)
        if streams.get('tag_ring_pose') is None or time_s is None or not math.isfinite(time_s):
            window = []
            success, details = None, {'reason': 'missing pose or sample time'}
            continue
        pose = load_array(streams['tag_ring_pose']).astype(float)
        if pose.shape != (7,) or not np.isfinite(pose).all() or np.linalg.norm(pose[3:]) == 0:
            window = []
            success, details = None, {'reason': 'invalid pose'}
            continue
        threaded = threading(pose, geometry, center, radius)
        if not threaded:
            window = []
            success, details = False, {'threaded': False, 'suspended': False}
            continue
        tag_height = float((pose[:3] + rotation(pose) @ tag_center)[2])
        evidence = contacts(sample, paths, object_paths, agent_paths, tag_height)
        if evidence is None or evidence[3]:
            window = []
            success, details = None, {'threaded': True, 'reason': 'unresolved contact evidence'}
            continue
        peg_load, other_load, agent_touch, _ = evidence
        if agent_touch:
            window = []
            success, details = False, {'threaded': True, 'agentContact': True, 'suspended': False}
            continue
        if window and time_s - window[-1]['t'] > 1.0/io['clock']['controlRateHz'] + 1e-6:
            window = []
        if window and time_s <= window[-1]['t']:
            window = window[:-1] if time_s == window[-1]['t'] else []
        window.append({'t': time_s, 'peg': peg_load, 'other': other_load})
        while len(window) > 1 and time_s - window[1]['t'] >= duration:
            window.pop(0)
        elapsed = time_s - window[0]['t']
        peg_total = sum(row['peg'] for row in window)
        other_total = sum(row['other'] for row in window)
        # Allow small incidental rubbing against the stand. The weight must
        # be borne by the peg rather than by a different contact surface.
        competing_support = other_total > 0.1 * peg_total
        details = {'threaded': True, 'observedSeconds': elapsed,
                   'pegVerticalImpulseNs': peg_total, 'otherVerticalImpulseNs': other_total,
                   'agentContact': False, 'competingSupport': competing_support}
        if competing_support:
            success = False
        elif peg_total <= 0:
            success = None
        else:
            success = elapsed >= duration - 1e-6
        details['suspended'] = success
    return result({'window': window}, success, details)
