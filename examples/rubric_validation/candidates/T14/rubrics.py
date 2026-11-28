"""T14: sweep every original debris body into the movable dustpan."""
import math

import numpy as np

from runtime.rubric_helpers import (
    truth_snapshot, load_array, update_pose_window,
    resolve_contact_paths, external_agent_paths, contact_pairs,
    contact_connected_components, has_external_contact,
)

# Frozen-input defaults; no import-time file dependency.
DEFAULTS = {'objectPaths': {'brush': '/World/Brush',
                 'debris_0': '/World/debris_0',
                 'debris_1': '/World/debris_1',
                 'debris_2': '/World/debris_2',
                 'debris_3': '/World/debris_3',
                 'debris_4': '/World/debris_4',
                 'debris_5': '/World/debris_5',
                 'debris_6': '/World/debris_6',
                 'debris_7': '/World/debris_7',
                 'dustpan': '/World/Dustpan',
                 'support_floor': '/World/SupportFloor',
                 'table': '/World/Table'},
 'contactActorPaths': ['/World/Brush',
                       '/World/Brush/collision/model',
                       '/World/Dustpan',
                       '/World/Dustpan/collision/model',
                       '/World/SupportFloor',
                       '/World/Table/E_body_2',
                       '/World/Table/E_body_2/P_187804ab40893cd9',
                       '/World/Table/E_body_2/P_2860db28ad668cd9',
                       '/World/Table/E_button1_9',
                       '/World/Table/E_button1_9/P_13949d6091c90cd9',
                       '/World/Table/E_button1_9/P_ef41cdbfcb090cd9',
                       '/World/Table/E_button2_10',
                       '/World/Table/E_button2_10/P_b2f89137db3d0cd9',
                       '/World/Table/E_button2_10/P_f8e7dcb900c70cd9',
                       '/World/Table/E_button3_8',
                       '/World/Table/E_button3_8/P_7248679c31c10cd9',
                       '/World/Table/E_button_1',
                       '/World/Table/E_button_1/P_5ce2db7c3fc90cd9',
                       '/World/Table/E_button_1/P_ab216331d4725fc',
                       '/World/Table/E_leg_3',
                       '/World/Table/E_leg_3/P_cb91a8c3d2a239d9',
                       '/World/Table/E_table_4',
                       '/World/Table/E_table_4/E_part1_7/P_384b798797996cd9',
                       '/World/Table/E_table_4/E_part1_7/P_4f2dfe01d7a24cd9',
                       '/World/Table/E_table_4/E_part2_5/P_73aff5dee3a90cd9',
                       '/World/Table/E_table_4/E_part3_6/P_bdf7c28213490cd9',
                       '/World/TableCollision_foot_0',
                       '/World/TableCollision_foot_1',
                       '/World/TableCollision_leg_0',
                       '/World/TableCollision_leg_1',
                       '/World/TableCollision_slab',
                       '/World/debris_0',
                       '/World/debris_1',
                       '/World/debris_2',
                       '/World/debris_3',
                       '/World/debris_4',
                       '/World/debris_5',
                       '/World/debris_6',
                       '/World/debris_7'],
 'debrisHulls': {'debris_0': [[-0.007, -0.0035, -0.004],
                              [-0.007, -0.0035, 0.004],
                              [-0.00476, 0.005, -0.004],
                              [-0.00476, 0.005, 0.004],
                              [-0.00252, -0.005, -0.004],
                              [-0.00252, -0.005, 0.004],
                              [0.0056, 0.004, -0.004],
                              [0.0056, 0.004, 0.004],
                              [0.007, -0.0024, -0.004],
                              [0.007, -0.0024, 0.004]],
                 'debris_1': [[-0.0085, -0.0042, -0.005],
                              [-0.0085, -0.0042, 0.005],
                              [-0.00578, 0.006, -0.005],
                              [-0.00578, 0.006, 0.005],
                              [-0.00306, -0.006, -0.005],
                              [-0.00306, -0.006, 0.005],
                              [0.0068, 0.0048, -0.005],
                              [0.0068, 0.0048, 0.005],
                              [0.0085, -0.00288, -0.005],
                              [0.0085, -0.00288, 0.005]],
                 'debris_2': [[-0.0065, -0.0056, -0.0045],
                              [-0.0065, -0.0056, 0.0045],
                              [-0.00442, 0.008, -0.0045],
                              [-0.00442, 0.008, 0.0045],
                              [-0.00234, -0.008, -0.0045],
                              [-0.00234, -0.008, 0.0045],
                              [0.0052, 0.0064, -0.0045],
                              [0.0052, 0.0064, 0.0045],
                              [0.0065, -0.00384, -0.0045],
                              [0.0065, -0.00384, 0.0045]],
                 'debris_3': [[-0.01, -0.00385, -0.004],
                              [-0.01, -0.00385, 0.004],
                              [-0.0068, 0.0055, -0.004],
                              [-0.0068, 0.0055, 0.004],
                              [-0.0036, -0.0055, -0.004],
                              [-0.0036, -0.0055, 0.004],
                              [0.008, 0.0044, -0.004],
                              [0.008, 0.0044, 0.004],
                              [0.01, -0.00264, -0.004],
                              [0.01, -0.00264, 0.004]],
                 'debris_4': [[-0.006, -0.0049, -0.0055],
                              [-0.006, -0.0049, 0.0055],
                              [-0.00408, 0.007, -0.0055],
                              [-0.00408, 0.007, 0.0055],
                              [-0.00216, -0.007, -0.0055],
                              [-0.00216, -0.007, 0.0055],
                              [0.0048, 0.0056, -0.0055],
                              [0.0048, 0.0056, 0.0055],
                              [0.006, -0.00336, -0.0055],
                              [0.006, -0.00336, 0.0055]],
                 'debris_5': [[-0.008, -0.0035, -0.0045],
                              [-0.008, -0.0035, 0.0045],
                              [-0.00544, 0.005, -0.0045],
                              [-0.00544, 0.005, 0.0045],
                              [-0.00288, -0.005, -0.0045],
                              [-0.00288, -0.005, 0.0045],
                              [0.0064, 0.004, -0.0045],
                              [0.0064, 0.004, 0.0045],
                              [0.008, -0.0024, -0.0045],
                              [0.008, -0.0024, 0.0045]],
                 'debris_6': [[-0.0075, -0.00455, -0.004],
                              [-0.0075, -0.00455, 0.004],
                              [-0.0051, 0.0065, -0.004],
                              [-0.0051, 0.0065, 0.004],
                              [-0.0027, -0.0065, -0.004],
                              [-0.0027, -0.0065, 0.004],
                              [0.006, 0.0052, -0.004],
                              [0.006, 0.0052, 0.004],
                              [0.0075, -0.00312, -0.004],
                              [0.0075, -0.00312, 0.004]],
                 'debris_7': [[-0.0055, -0.0035, -0.005],
                              [-0.0055, -0.0035, 0.005],
                              [-0.00374, 0.005, -0.005],
                              [-0.00374, 0.005, 0.005],
                              [-0.00198, -0.005, -0.005],
                              [-0.00198, -0.005, 0.005],
                              [0.0044, 0.004, -0.005],
                              [0.0044, 0.004, 0.005],
                              [0.0055, -0.0024, -0.005],
                              [0.0055, -0.0024, 0.005]]},
 'dustpanFloorOutline': [[-0.0916, -0.0595],
                         [-0.0915, -0.0639],
                         [-0.0874, -0.1393],
                         [-0.0873, -0.1395],
                         [-0.0871, -0.1397],
                         [-0.0869, -0.1398],
                         [-0.0863, -0.1399],
                         [0.0863, -0.1399],
                         [0.0866, -0.1398],
                         [0.0868, -0.1397],
                         [0.087, -0.1395],
                         [0.0871, -0.1393],
                         [0.0914, -0.0636],
                         [0.0914, -0.0595],
                         [0.091, -0.0526],
                         [0.0904, -0.0485],
                         [0.09, -0.0463],
                         [0.0889, -0.0414],
                         [0.0883, -0.0392],
                         [0.0879, -0.0378],
                         [0.086, -0.032],
                         [0.0849, -0.029],
                         [0.0841, -0.0272],
                         [0.083, -0.0249],
                         [0.0816, -0.0224],
                         [0.0807, -0.0209],
                         [0.0796, -0.0195],
                         [0.0691, -0.0062],
                         [0.0643, -0.0003],
                         [0.0627, 0.0015],
                         [0.0588, 0.0054],
                         [0.052, 0.0106],
                         [0.0451, 0.0154],
                         [0.0426, 0.017],
                         [0.0329, 0.0221],
                         [0.026, 0.0243],
                         [0.022, 0.0255],
                         [0.0188, 0.0263],
                         [0.0107, 0.0276],
                         [0.0012, 0.0281],
                         [-0.0069, 0.0279],
                         [-0.0092, 0.0277],
                         [-0.0142, 0.027],
                         [-0.0226, 0.0255],
                         [-0.0274, 0.0242],
                         [-0.031, 0.023],
                         [-0.0396, 0.0189],
                         [-0.0418, 0.0178],
                         [-0.0447, 0.0161],
                         [-0.0521, 0.0112],
                         [-0.0589, 0.0054],
                         [-0.0638, 0.0004],
                         [-0.0648, -0.0007],
                         [-0.0685, -0.0049],
                         [-0.0793, -0.0187],
                         [-0.0818, -0.0221],
                         [-0.0825, -0.0234],
                         [-0.0848, -0.0281],
                         [-0.0859, -0.0308],
                         [-0.0874, -0.035],
                         [-0.0883, -0.038],
                         [-0.0892, -0.0415],
                         [-0.0901, -0.0455],
                         [-0.0905, -0.048],
                         [-0.0907, -0.0495],
                         [-0.0909, -0.051],
                         [-0.0915, -0.0558]],
 'dustpanFloorZ': -0.023703,
 'dustpanRimZ': 0.023725705,
 'tableTopZ': 0.743542597,
 'brushLocalMin': [-0.018742237, -0.041392822, -0.125137687],
 'brushLocalMax': [0.018657764, 0.041407183, 0.124862298]}


def _parameters(task):
    supplied = task.get('parameters', {}) if isinstance(task, dict) else getattr(task, 'parameters', {})
    return {**DEFAULTS, **(supplied or {})}


def _rotation(q):
    w, x, y, z = q / np.linalg.norm(q)
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z), 2*(x*z + w*y)],
        [2*(x*y + w*z), 1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y), 2*(y*z + w*x), 1 - 2*(x*x + y*y)],
    ])


def _relative_pose(pose, pan, rotation):
    # Quaternion product conjugate(pan) * pose, in wxyz order.
    a, b = pan[3], -pan[4:]
    c, d = pose[3], pose[4:]
    return np.r_[rotation.T @ (pose[:3] - pan[:3]), a*c - b @ d,
                 a*d + c*b + np.cross(b, d)]


def _read(streams, key, size):
    if key not in streams or streams[key] is None:
        return None
    value = load_array(streams[key]).astype(float)
    if value.shape != (size,) or not np.isfinite(value).all():
        return None
    if size == 7 and not np.any(value[3:]):
        return None
    return value


def _geometry(poses, p):
    pan = poses['dustpan']
    rotation = _rotation(pan[3:])
    polygon = np.asarray(p['dustpanFloorOutline'])
    edges = np.roll(polygon, -1, axis=0) - polygon
    lengths = np.linalg.norm(edges, axis=1)
    result, relative = {}, {}
    for name, vertices in p['debrisHulls'].items():
        pose = poses[name]
        local = (np.asarray(vertices) @ _rotation(pose[3:]).T + pose[:3] - pan[:3]) @ rotation
        delta = local[:, None, :2] - polygon[None, :, :]
        signed = (edges[:, 0]*delta[:, :, 1] - edges[:, 1]*delta[:, :, 0]) / lengths
        low, high = local.min(axis=0), local.max(axis=0)
        # A few millimetres allow collision skin and lip overlap, not objects outside the pan.
        inside = (signed.min() >= -0.003 and low[2] >= p['dustpanFloorZ'] - 0.004
                  and high[2] <= p['dustpanRimZ'] + 0.006 and rotation[2, 2] > 0.25)
        result[name] = {'inside': bool(inside), 'low': low, 'high': high}
        relative[name] = _relative_pose(pose, pan, rotation).tolist()
    return result, relative


def _root(path, roots):
    if path is None:
        return None
    for root in roots:
        if path == root or path.startswith(root + '/'):
            return root
    return path


def _result(state, success, details):
    return {'state': state, 'result': {'success': success, 'terminated': success is True,
            'reward': None if success is None else float(success), 'details': details}}


def _advance(sample, state, p, paths, external):
    names = list(p['debrisHulls'])
    objects = p['objectPaths']
    roots = list(objects.values())
    bodies = ['brush', 'dustpan'] + names
    streams = sample.get('streams', {})
    poses = {n: _read(streams, n + '_pose', 7) for n in bodies}
    velocities = {n: _read(streams, n + '_velocity', 6) for n in bodies}
    t = float(sample.get('time', sample.get('sampleTime', 0)))
    if any(v is None for v in poses.values()) or any(v is None for v in velocities.values()):
        state['window'] = []
        state['gap'] = True
        return None, {'reason': 'missing or invalid rigid-body measurements'}
    geom, relative = _geometry(poses, p)
    if 'prev' not in state:
        state.update(prev={n: poses[n].tolist() for n in bodies}, time=t,
                     prevVelocity={n: velocities[n].tolist() for n in bodies},
                     anchor={n: poses[n][:3].tolist() for n in names},
                     swept={n: 0.0 for n in names}, lastTool={}, violations=[],
                     external=[], support=[], window=[], gap=False,
                     previousInside={n: geom[n]['inside'] for n in names})
    dt = t - state['time']
    if dt < -1e-9:
        state['window'] = []
        return None, {'reason': 'nonmonotonic truth time'}
    contacts_available = bool(paths) and all(streams.get(key) is not None for key in
                                            ('contacts_headers', 'contacts_points', 'contacts_impulses'))
    pairs = contact_pairs(sample, paths,
                          points_key='contacts_points' if streams.get('contacts_points') is not None else None,
                          impulses_key='contacts_impulses' if streams.get('contacts_impulses') is not None else None,
                          include_lost=True) if streams.get('contacts_headers') is not None and paths else []
    targets = {objects[n] for n in names}
    # Actor paths in the original table (including standalone table colliders) are scene bodies.
    base = set(DEFAULTS['contactActorPaths']) | set(roots)
    active_external = {tuple(x) for x in state['external']}
    support_edges = {tuple(x) for x in state['support']}
    tool_edges = []
    unknown = False
    for pair in pairs:
        a, b = (_root(pair[k], roots) for k in ('actor0', 'actor1'))
        # Scene collider paths can be separate roots, while robot paths may be arbitrary.
        for target, other in ((a, b), (b, a)):
            if target not in targets:
                continue
            if other is None:
                unknown = True
                other = '<unresolved>'
            if (other == '<unresolved>' or other not in base and other not in roots
                    or has_external_contact([pair], [target], external)):
                edge = (target, other)
                if pair['eventCode'] == 1:
                    active_external.discard(edge)
                else:
                    active_external.add(edge)
        if a is None or b is None:
            continue
        edge = tuple(sorted((a, b)))
        if pair['eventCode'] == 1:
            support_edges.discard(edge)
            continue
        # Require a real contact manifold and its matching native arrays, not a name-only event.
        points, impulses = pair['points'], pair['impulses']
        if (pair['unknownIndex'] or points is None or impulses is None or not len(points)
                or not np.isfinite(points).all() or not np.isfinite(impulses).all()):
            continue
        if (a in targets | {objects['brush']} and b in targets | {objects['brush']}
                and pair['maxImpulse'] > 1e-9):
            tool_edges.append((a, b))
        if (a in targets | {objects['dustpan']} and b in targets | {objects['dustpan']}
                and pair['maxImpulse'] > 1e-9):
            support_edges.add(edge)
    connected = contact_connected_components(tool_edges, [objects['brush']], allowed=targets)
    external_targets = {a for a, _ in active_external}
    previous = state['prev']
    for n in names:
        path = objects[n]
        moved = math.dist(previous[n][:3], poses[n][:3])
        horizontal = math.dist(previous[n][:2], poses[n][:2])
        # Sweeping requires horizontal progress near the source tabletop, not
        # merely lifting a piece on the brush and dropping it into the pan.
        radius = float(np.linalg.norm(p['debrisHulls'][n], axis=1).max())
        near_table = lambda z: abs(z - p['tableTopZ']) <= radius + 0.018
        sweep_progress = horizontal if (near_table(previous[n][2]) and
                                         (near_table(poses[n][2]) or geom[n]['inside'])) else 0.0
        anchor_moved = math.dist(state['anchor'][n], poses[n][:3])
        if path in external_targets and moved > 0.002 and not state['previousInside'][n]:
            if n not in state['violations']:
                state['violations'].append(n)
        if path in connected and path not in external_targets:
            if not state['previousInside'][n]:
                state['swept'][n] += sweep_progress
            state['lastTool'][n] = t
            state['anchor'][n] = poses[n][:3].tolist()
        elif geom[n]['inside'] and state['previousInside'][n]:
            # Carrying or settling already collected debris is not another sweep.
            state['anchor'][n] = poses[n][:3].tolist()
        else:
            speed = max(np.linalg.norm(velocities[n][:3]), np.linalg.norm(state['prevVelocity'][n][:3]))
            coasting = (n in state['lastTool'] and t - state['lastTool'][n] <= 0.4
                        and moved <= speed * dt + 0.003 and path not in external_targets)
            if coasting:
                state['swept'][n] += sweep_progress
                state['anchor'][n] = poses[n][:3].tolist()
            elif anchor_moved > 0.012 and n not in state['violations']:
                state['violations'].append(n)
        if not geom[n]['inside']:
            support_edges = {e for e in support_edges if path not in e}

    # Support is a contact chain rooted in the pan floor. A floating object merely
    # touching a side or another floating piece is not supported.
    pan_path = objects['dustpan']
    supported = set()
    for n in names:
        edge = tuple(sorted((objects[n], pan_path)))
        if (geom[n]['inside'] and edge in support_edges
                and geom[n]['low'][2] <= p['dustpanFloorZ'] + 0.006):
            supported.add(n)
    for _ in names:
        for n in names:
            if n in supported or not geom[n]['inside']:
                continue
            for lower in tuple(supported):
                a, b = geom[n], geom[lower]
                overlap = np.minimum(a['high'][:2], b['high'][:2]) - np.maximum(a['low'][:2], b['low'][:2])
                if (tuple(sorted((objects[n], objects[lower]))) in support_edges
                        and np.all(overlap >= -0.002) and a['low'][2] > b['low'][2] + 0.002
                        and abs(a['low'][2] - b['high'][2]) <= 0.006):
                    supported.add(n)
                    break
    inside = [n for n in names if geom[n]['inside']]
    swept = [n for n in names if state['swept'][n] >= 0.004]
    # Relative pose stability allows the movable pan to be held or shifted. Wide
    # velocity bounds reject actual flying/spinning debris, not solver chatter.
    pan_v = velocities['dustpan']
    quiet = all(np.linalg.norm(velocities[n][:3] - pan_v[:3] -
                               np.cross(pan_v[3:], poses[n][:3] - poses['dustpan'][:3])) < 0.15
                and np.linalg.norm(velocities[n][3:] - pan_v[3:]) < 3.0 for n in names)
    ready = (len(inside) == len(supported) == len(swept) == len(names) and quiet
             and not state['violations'] and not active_external and not unknown and contacts_available
             and not state['gap'])
    state['window'], metrics = update_pose_window(state['window'], t, relative, 0.4, active=ready)
    stable = (metrics['durationS'] >= 0.25 and metrics['sampleCount'] >= 3
              and metrics['maxTranslationM'] <= 0.004 and metrics['maxRotationRad'] <= 0.18)
    state.update(prev={n: poses[n].tolist() for n in bodies}, time=t,
                 prevVelocity={n: velocities[n].tolist() for n in bodies},
                 previousInside={n: geom[n]['inside'] for n in names},
                 support=[list(e) for e in sorted(support_edges)],
                 external=[list(e) for e in sorted(active_external)])
    details = {'inside': inside, 'swept': swept, 'supported': sorted(supported),
               'unauthorizedMovement': state['violations'][:],
               'externalContacts': state['external'], 'stability': metrics,
               'velocityGuard': bool(quiet), 'contactMeasurementsAvailable': contacts_available}
    if ready and stable:
        return True, details
    if state['violations'] or len(inside) < len(names) or active_external:
        return False, details
    if not contacts_available or state['gap'] or unknown or len(supported) < len(names):
        return None, details
    return False, details


def evaluate(task, facts, state):
    p = _parameters(task)
    snapshot = truth_snapshot(facts)
    paths = resolve_contact_paths(facts, p, 'contacts_headers')
    external = external_agent_paths(facts)
    if facts['phase'] == 'reset':
        state = {}
        _, details = _advance(snapshot, state, p, paths, external)
        return _result(state, False if 'prev' in state else None, details)
    if not state or 'prev' not in state:
        return _result(state, None, {'reason': 'missing verified reset'})
    # The high-rate streams are sampled every physical tick; inspect them before
    # the committed control-boundary snapshot so transient violations are retained.
    samples = list(facts.get('physicalSamples') or [])
    for sample in samples:
        _advance(sample, state, p, paths, external)
    success, details = _advance(snapshot, state, p, paths, external)
    return _result(state, success, details)
